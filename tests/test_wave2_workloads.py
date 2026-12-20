"""Tests for Wave 2 workload parsers (Jobs, CronJobs, DaemonSets, ReplicaSets)."""

from __future__ import annotations

import copy
import re
from datetime import UTC, datetime

import pytest

from kuno.k8s.workload_parsers import (
    build_cronjob_manual_job,
    parse_cronjob,
    parse_daemonset,
    parse_job,
    parse_replicaset,
    workload_detail_fields,
)
from kuno.models import CronJobRow, DaemonSetRow, JobRow, ReplicaSetRow

_NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
_CREATED = "2026-01-01T11:55:00Z"
_RFC1123 = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def _job(
    *,
    metadata: dict[str, object] | None = None,
    spec: dict[str, object] | None = None,
    status: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "metadata": metadata
        if metadata is not None
        else {
            "name": "backup",
            "namespace": "prod",
            "creationTimestamp": "2026-01-01T11:55:00Z",
            "ownerReferences": [
                {"kind": "Job", "name": "ignored", "controller": False},
                {"kind": "CronJob", "name": "nightly", "controller": True},
            ],
        },
        "spec": spec
        if spec is not None
        else {
            "completions": 2,
            "selector": {"matchLabels": {"tier": "batch", "app": "backup"}},
            "template": {"spec": {"containers": [{"name": "worker"}, {"name": "sidecar"}]}},
        },
        "status": status if status is not None else {},
    }


def _cronjob(
    *,
    metadata: dict[str, object] | None = None,
    spec: dict[str, object] | None = None,
    status: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "metadata": metadata
        if metadata is not None
        else {
            "name": "nightly",
            "namespace": "prod",
            "creationTimestamp": "2026-01-01T11:55:00Z",
        },
        "spec": spec
        if spec is not None
        else {
            "schedule": "0 * * * *",
            "suspend": False,
            "concurrencyPolicy": "Forbid",
            "jobTemplate": {
                "spec": {
                    "template": {"spec": {"containers": [{"name": "worker"}, {"name": "helper"}]}}
                }
            },
        },
        "status": status if status is not None else {},
    }


def _daemonset(
    *,
    metadata: dict[str, object] | None = None,
    spec: dict[str, object] | None = None,
    status: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "metadata": metadata
        if metadata is not None
        else {
            "name": "agent",
            "namespace": "kube-system",
            "creationTimestamp": "2026-01-01T11:55:00Z",
        },
        "spec": spec
        if spec is not None
        else {
            "template": {
                "spec": {
                    "nodeSelector": {"zone": "a", "role": "worker"},
                    "containers": [
                        {
                            "name": "agent",
                            "resources": {"requests": {"cpu": "250m", "memory": "128Mi"}},
                        },
                        {
                            "name": "proxy",
                            "resources": {"requests": {"cpu": "0.5", "memory": "64Mi"}},
                        },
                        {"name": "sidecar"},
                    ],
                }
            }
        },
        "status": status
        if status is not None
        else {
            "desiredNumberScheduled": 5,
            "currentNumberScheduled": 5,
            "numberReady": 4,
            "updatedNumberScheduled": 5,
            "numberAvailable": 3,
        },
    }


def _replicaset(
    *,
    metadata: dict[str, object] | None = None,
    spec: dict[str, object] | None = None,
    status: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "metadata": metadata
        if metadata is not None
        else {
            "name": "web-abc",
            "namespace": "prod",
            "creationTimestamp": "2026-01-01T11:55:00Z",
            "ownerReferences": [{"kind": "Deployment", "name": "web", "controller": True}],
        },
        "spec": spec
        if spec is not None
        else {
            "replicas": 3,
            "template": {"spec": {"containers": [{"name": "web"}, {"name": "metrics"}]}},
        },
        "status": status if status is not None else {"replicas": 3, "readyReplicas": 2},
    }


# --------------------------------------------------------------------------- Jobs


def test_parse_job_complete_condition_and_fields() -> None:
    raw = _job(
        status={
            "succeeded": 2,
            "active": 0,
            "failed": 0,
            "startTime": "2026-01-01T11:58:00Z",
            "completionTime": "2026-01-01T11:59:30Z",
            "conditions": [{"type": "Complete", "status": "True"}],
        }
    )

    row = parse_job(raw, _NOW)

    assert row == JobRow(
        name="backup",
        succeeded=2,
        completions=2,
        active=0,
        failed=0,
        status="Complete",
        duration_seconds=90,
        age_seconds=300,
        containers=("worker", "sidecar"),
        selector="app=backup,tier=batch",
        owner="cronjob/nightly",
        namespace="prod",
    )


def test_parse_job_failed_condition() -> None:
    raw = _job(
        status={
            "succeeded": 1,
            "failed": 2,
            "conditions": [{"type": "Failed", "status": "True"}],
        }
    )

    row = parse_job(raw, _NOW)

    assert row is not None
    assert row.status == "Failed"
    assert row.failed == 2


def test_parse_job_running_when_active() -> None:
    raw = _job(
        status={
            "active": 2,
            "succeeded": 0,
            "startTime": "2026-01-01T11:58:00Z",
        }
    )

    row = parse_job(raw, _NOW)

    assert row is not None
    assert row.status == "Running"
    assert row.active == 2
    assert row.duration_seconds == 120


def test_parse_job_suspended_overrides_conditions() -> None:
    raw = _job(spec={"suspend": True, "template": {"spec": {"containers": []}}})
    raw["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}

    row = parse_job(raw, _NOW)

    assert row is not None
    assert row.status == "Suspended"
    assert row.duration_seconds is None


def test_parse_job_pending_defaults() -> None:
    raw = {"metadata": {"name": "bare"}}

    row = parse_job(raw, _NOW)

    assert row is not None
    assert row.completions == 1
    assert row.status == "Pending"
    assert row.succeeded == 0
    assert row.active == 0
    assert row.failed == 0
    assert row.duration_seconds is None
    assert row.age_seconds is None
    assert row.containers == ()
    assert row.selector == "-"
    assert row.owner == "-"
    assert row.namespace == ""


@pytest.mark.parametrize("completions", [True, "3", 2.0, None])
def test_parse_job_invalid_completions_defaults_to_one(completions: object) -> None:
    raw = _job(spec={"completions": completions})

    row = parse_job(raw, _NOW)

    assert row is not None
    assert row.completions == 1


def test_parse_job_complete_from_succeeded_without_condition() -> None:
    raw = _job(status={"succeeded": 2}, spec={"completions": 2})

    row = parse_job(raw, _NOW)

    assert row is not None
    assert row.status == "Complete"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ({}, None),
        ({"startTime": "not-a-date"}, None),
        ({"startTime": "2026-01-01T11:58:00Z"}, 120),
        (
            {
                "startTime": "2026-01-01T11:58:00Z",
                "completionTime": "2026-01-01T11:59:00Z",
            },
            60,
        ),
        (
            {
                "startTime": "2026-01-01T11:58:00Z",
                "completionTime": "bad-timestamp",
            },
            120,
        ),
        (
            {
                "startTime": "2026-01-01T11:58:00Z",
                "completionTime": "2026-01-01T11:50:00Z",
            },
            0,
        ),
        ({"startTime": "2026-01-01T13:58:00+02:00"}, 120),
    ],
)
def test_parse_job_duration_cases(status: dict[str, object], expected: int | None) -> None:
    row = parse_job(_job(status=status), _NOW)

    assert row is not None
    assert row.duration_seconds == expected


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"metadata": {}},
        {"metadata": {"name": ""}},
        {"metadata": "not-a-mapping"},
    ],
)
def test_parse_job_missing_name_returns_none(raw: dict[str, object]) -> None:
    assert parse_job(raw, _NOW) is None


def test_parse_job_selector_capped_and_owner_fallback() -> None:
    raw = _job(
        metadata={"name": "backup"},
        spec={
            "selector": {
                "matchLabels": {
                    "a": "1",
                    "b": "2",
                    "c": "3",
                    "d": "4",
                    "e": "5",
                }
            }
        },
    )

    row = parse_job(raw, _NOW)

    assert row is not None
    assert row.selector == "a=1,b=2,c=3,d=4,e=5"
    assert row.owner == "-"

    capped_raw = _job(
        metadata={"name": "backup"},
        spec={"selector": {"matchLabels": {f"key{index}": f"value{index}" for index in range(10)}}},
    )
    capped = parse_job(capped_raw, _NOW)
    assert capped is not None
    assert len(capped.selector) == 40
    assert capped.selector.endswith("...")


def test_parse_job_condition_not_true_is_ignored() -> None:
    raw = _job(status={"conditions": [{"type": "Complete", "status": "False"}]})

    row = parse_job(raw, _NOW)

    assert row is not None
    assert row.status == "Pending"


# ---------------------------------------------------------------------- CronJobs


def test_parse_cronjob_active_fields() -> None:
    raw = _cronjob(
        status={
            "active": [{"name": "nightly-1"}, {"name": "nightly-2"}],
            "lastScheduleTime": "2026-01-01T11:45:00Z",
        }
    )

    row = parse_cronjob(raw, _NOW)

    assert row == CronJobRow(
        name="nightly",
        schedule="0 * * * *",
        suspended=False,
        active=2,
        last_schedule_seconds=900,
        age_seconds=300,
        concurrency_policy="Forbid",
        containers=("worker", "helper"),
        namespace="prod",
    )


def test_parse_cronjob_suspended() -> None:
    spec = _cronjob()["spec"]
    assert isinstance(spec, dict)
    spec["suspend"] = True

    row = parse_cronjob(_cronjob(spec=spec), _NOW)

    assert row is not None
    assert row.suspended is True
    assert row.active == 0
    assert row.last_schedule_seconds is None


def test_parse_cronjob_defaults_and_string_suspend() -> None:
    raw = {
        "metadata": {"name": "minimal"},
        "spec": {"suspend": "true"},
        "status": {"lastScheduleTime": "bad"},
    }

    row = parse_cronjob(raw, _NOW)

    assert row is not None
    assert row.schedule == "-"
    assert row.suspended is False
    assert row.active == 0
    assert row.last_schedule_seconds is None
    assert row.age_seconds is None
    assert row.concurrency_policy == "Allow"
    assert row.containers == ()
    assert row.namespace == ""


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"metadata": {}},
        {"metadata": {"name": ""}},
        {"metadata": "not-a-mapping"},
    ],
)
def test_parse_cronjob_missing_name_returns_none(raw: dict[str, object]) -> None:
    assert parse_cronjob(raw, _NOW) is None


# --------------------------------------------------------------------- DaemonSets


def test_parse_daemonset_fields_and_requests() -> None:
    row = parse_daemonset(_daemonset(), _NOW)

    assert row == DaemonSetRow(
        name="agent",
        desired=5,
        current=5,
        ready=4,
        up_to_date=5,
        available=3,
        age_seconds=300,
        containers=("agent", "proxy", "sidecar"),
        node_selector="role=worker,zone=a",
        cpu_req_m=750,
        mem_req_b=192 * 1024**2,
        namespace="kube-system",
    )


def test_parse_daemonset_no_requests_and_defaults() -> None:
    raw = {
        "metadata": {"name": "bare"},
        "spec": {"template": {"spec": {"containers": [{"name": "agent"}]}}},
    }

    row = parse_daemonset(raw, _NOW)

    assert row is not None
    assert row.desired == 0
    assert row.current == 0
    assert row.ready == 0
    assert row.up_to_date == 0
    assert row.available == 0
    assert row.age_seconds is None
    assert row.node_selector == "-"
    assert row.cpu_req_m is None
    assert row.mem_req_b is None
    assert row.namespace == ""


def test_parse_daemonset_partial_requests() -> None:
    raw = _daemonset(
        spec={
            "template": {
                "spec": {
                    "containers": [
                        {"name": "one", "resources": {"requests": {"cpu": "100m"}}},
                        {"name": "two", "resources": {"requests": {"memory": "10Mi"}}},
                    ]
                }
            }
        }
    )

    row = parse_daemonset(raw, _NOW)

    assert row is not None
    assert row.cpu_req_m == 100
    assert row.mem_req_b == 10 * 1024**2


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"metadata": {}},
        {"metadata": {"name": ""}},
        {"metadata": "not-a-mapping"},
    ],
)
def test_parse_daemonset_missing_name_returns_none(raw: dict[str, object]) -> None:
    assert parse_daemonset(raw, _NOW) is None


# --------------------------------------------------------------------- ReplicaSets


def test_parse_replicaset_fields() -> None:
    row = parse_replicaset(_replicaset(), _NOW)

    assert row == ReplicaSetRow(
        name="web-abc",
        desired=3,
        current=3,
        ready=2,
        owner="deployment/web",
        age_seconds=300,
        containers=("web", "metrics"),
        namespace="prod",
    )


def test_parse_replicaset_zero_replicas_stays_zero() -> None:
    raw = _replicaset(spec={"replicas": 0, "template": {"spec": {"containers": []}}})

    row = parse_replicaset(raw, _NOW)

    assert row is not None
    assert row.desired == 0


@pytest.mark.parametrize("spec", [{}, {"replicas": True}, {"replicas": "3"}])
def test_parse_replicaset_omitted_or_invalid_replicas_defaults_to_one(
    spec: dict[str, object],
) -> None:
    raw = _replicaset(spec=spec)

    row = parse_replicaset(raw, _NOW)

    assert row is not None
    assert row.desired == 1


def test_parse_replicaset_defaults_and_owner_skip() -> None:
    raw = {
        "metadata": {
            "name": "bare",
            "ownerReferences": [{"kind": "Deployment", "name": "web", "controller": False}],
        }
    }

    row = parse_replicaset(raw, _NOW)

    assert row is not None
    assert row.current == 0
    assert row.ready == 0
    assert row.owner == "-"
    assert row.age_seconds is None
    assert row.containers == ()
    assert row.namespace == ""


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"metadata": {}},
        {"metadata": {"name": ""}},
        {"metadata": "not-a-mapping"},
    ],
)
def test_parse_replicaset_missing_name_returns_none(raw: dict[str, object]) -> None:
    assert parse_replicaset(raw, _NOW) is None


# ----------------------------------------------------------- workload_detail_fields


def test_workload_detail_fields_job() -> None:
    row = JobRow(
        name="backup",
        succeeded=2,
        completions=2,
        active=0,
        failed=1,
        status="Complete",
        duration_seconds=90,
        age_seconds=300,
        containers=("worker", "sidecar"),
        selector="app=backup",
        owner="cronjob/nightly",
        namespace="prod",
    )

    fields = workload_detail_fields(row)

    assert ("status", "Complete") in fields
    assert ("succeeded", "2/2") in fields
    assert ("active", "0") in fields
    assert ("failed", "1") in fields
    assert ("duration", "1m") in fields
    assert ("age", "5m") in fields
    assert ("containers", "worker, sidecar") in fields
    assert ("selector", "app=backup") in fields
    assert ("owner", "cronjob/nightly") in fields
    assert ("namespace", "prod") in fields


def test_workload_detail_fields_job_fallbacks() -> None:
    row = JobRow(
        name="backup",
        succeeded=1,
        completions=None,
        active=3,
        failed=0,
        status="Running",
        duration_seconds=None,
        age_seconds=None,
        containers=(),
    )

    fields = dict(workload_detail_fields(row))

    assert fields["succeeded"] == "1"
    assert fields["duration"] == "-"
    assert fields["age"] == "-"
    assert fields["containers"] == "-"
    assert fields["namespace"] == "-"


def test_workload_detail_fields_cronjob() -> None:
    row = CronJobRow(
        name="nightly",
        schedule="0 * * * *",
        suspended=True,
        active=2,
        last_schedule_seconds=900,
        age_seconds=300,
        concurrency_policy="Forbid",
        containers=("worker",),
        namespace="prod",
    )

    fields = dict(workload_detail_fields(row))

    assert fields == {
        "schedule": "0 * * * *",
        "suspended": "yes",
        "active": "2",
        "last schedule": "15m",
        "concurrency policy": "Forbid",
        "age": "5m",
        "containers": "worker",
        "namespace": "prod",
    }


def test_workload_detail_fields_daemonset() -> None:
    row = DaemonSetRow(
        name="agent",
        desired=5,
        current=5,
        ready=4,
        up_to_date=5,
        available=3,
        age_seconds=300,
        containers=("agent", "proxy"),
        node_selector="role=worker",
        cpu_req_m=750,
        mem_req_b=192 * 1024**2,
        namespace="kube-system",
    )

    fields = dict(workload_detail_fields(row))

    assert fields == {
        "desired": "5",
        "current": "5",
        "ready": "4",
        "up-to-date": "5",
        "available": "3",
        "age": "5m",
        "containers": "agent, proxy",
        "node selector": "role=worker",
        "cpu": "req 750m",
        "memory": "req 192Mi",
        "namespace": "kube-system",
    }


def test_workload_detail_fields_daemonset_missing_requests() -> None:
    row = DaemonSetRow(
        name="agent",
        desired=0,
        current=0,
        ready=0,
        up_to_date=0,
        available=0,
        age_seconds=None,
        containers=(),
    )

    fields = dict(workload_detail_fields(row))

    assert fields["cpu"] == "req -"
    assert fields["memory"] == "req -"
    assert fields["containers"] == "-"
    assert fields["node selector"] == "-"
    assert fields["namespace"] == "-"


def test_workload_detail_fields_replicaset() -> None:
    row = ReplicaSetRow(
        name="web-abc",
        desired=3,
        current=3,
        ready=2,
        owner="deployment/web",
        age_seconds=300,
        containers=("web",),
        namespace="prod",
    )

    fields = dict(workload_detail_fields(row))

    assert fields == {
        "desired": "3",
        "current": "3",
        "ready": "2",
        "owner": "deployment/web",
        "age": "5m",
        "containers": "web",
        "namespace": "prod",
    }


# ------------------------------------------------------------ build_cronjob_manual_job


def _manual_cronjob(
    *,
    name: object = "nightly",
    namespace: object = "prod",
    uid: object = "uid-123",
    job_template: object = None,
) -> dict[str, object]:
    metadata: dict[str, object] = {}
    if name is not None:
        metadata["name"] = name
    if namespace is not None:
        metadata["namespace"] = namespace
    if uid is not None:
        metadata["uid"] = uid
    template: object = {
        "metadata": {
            "annotations": {"team": "data", "bad": 7},
            "labels": {"app": "backup", "num": 5},
        },
        "spec": {
            "backoffLimit": 2,
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "worker",
                            "image": "busybox:1.36",
                            "env": [{"name": "MODE", "value": "manual"}],
                        }
                    ]
                }
            },
        },
    }
    if job_template is not None:
        template = job_template
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": metadata,
        "spec": {"schedule": "0 * * * *", "jobTemplate": template},
    }


def test_build_cronjob_manual_job_normal() -> None:
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    raw = _manual_cronjob()

    result = build_cronjob_manual_job(raw, now=now)

    timestamp = int(now.timestamp())
    assert result["apiVersion"] == "batch/v1"
    assert result["kind"] == "Job"
    metadata = result["metadata"]
    assert isinstance(metadata, dict)
    assert metadata["name"] == f"nightly-manual-{timestamp}"
    assert metadata["namespace"] == "prod"
    assert metadata["annotations"] == {
        "team": "data",
        "cronjob.kubernetes.io/instantiate": "manual",
    }
    assert metadata["labels"] == {"app": "backup"}
    assert metadata["ownerReferences"] == [
        {
            "apiVersion": "batch/v1",
            "kind": "CronJob",
            "name": "nightly",
            "uid": "uid-123",
            "controller": True,
            "blockOwnerDeletion": True,
        }
    ]
    raw_spec = raw["spec"]
    assert isinstance(raw_spec, dict)
    job_template = raw_spec["jobTemplate"]
    assert isinstance(job_template, dict)
    assert result["spec"] == job_template["spec"]


def test_build_cronjob_manual_job_uses_current_time_when_now_omitted() -> None:
    before = int(datetime.now(UTC).timestamp())
    result = build_cronjob_manual_job(_manual_cronjob())
    after = int(datetime.now(UTC).timestamp())

    metadata = result["metadata"]
    assert isinstance(metadata, dict)
    name = metadata["name"]
    assert isinstance(name, str)
    suffix = int(name.rsplit("-", 1)[1])
    assert before <= suffix <= after


@pytest.mark.parametrize("uid", [None, "", 123])
def test_build_cronjob_manual_job_omits_owner_references_without_uid(uid: object) -> None:
    result = build_cronjob_manual_job(_manual_cronjob(uid=uid), now=_NOW)

    metadata = result["metadata"]
    assert isinstance(metadata, dict)
    assert "ownerReferences" not in metadata


def test_build_cronjob_manual_job_annotations_override_and_absent_metadata() -> None:
    raw = _manual_cronjob(
        namespace=None,
        uid=None,
        job_template={
            "metadata": {
                "annotations": {
                    "cronjob.kubernetes.io/instantiate": "old",
                    "keep": "yes",
                    "drop": None,
                }
            },
            "spec": {"template": {"spec": {"containers": []}}},
        },
    )

    result = build_cronjob_manual_job(raw, now=_NOW)

    metadata = result["metadata"]
    assert isinstance(metadata, dict)
    assert metadata["annotations"] == {
        "cronjob.kubernetes.io/instantiate": "manual",
        "keep": "yes",
    }
    assert "labels" not in metadata
    assert "namespace" not in metadata

    bare = build_cronjob_manual_job(
        _manual_cronjob(namespace=None, uid=None, job_template={"spec": {"backoffLimit": 1}}),
        now=_NOW,
    )
    bare_metadata = bare["metadata"]
    assert isinstance(bare_metadata, dict)
    assert bare_metadata["annotations"] == {"cronjob.kubernetes.io/instantiate": "manual"}
    assert "labels" not in bare_metadata
    assert "namespace" not in bare_metadata
    assert "ownerReferences" not in bare_metadata


@pytest.mark.parametrize(
    "name",
    [
        "a" * 63,
        "x" * 41 + "-" + "y" * 30,
        "a" * 42 + "-trailing-name",
    ],
)
def test_build_cronjob_manual_job_long_name_is_rfc1123_and_short(name: str) -> None:
    result = build_cronjob_manual_job(_manual_cronjob(name=name), now=_NOW)

    metadata = result["metadata"]
    assert isinstance(metadata, dict)
    job_name = metadata["name"]
    assert isinstance(job_name, str)
    assert len(job_name) <= 63
    assert _RFC1123.match(job_name)
    assert not job_name.endswith("-")
    assert "-manual-" in job_name


def test_build_cronjob_manual_job_all_hyphen_prefix_falls_back_to_job() -> None:
    result = build_cronjob_manual_job(_manual_cronjob(name="-" * 10), now=_NOW)

    metadata = result["metadata"]
    assert isinstance(metadata, dict)
    job_name = metadata["name"]
    assert isinstance(job_name, str)
    assert job_name.startswith("job-manual-")
    assert _RFC1123.match(job_name)


def test_build_cronjob_manual_job_deep_copies_spec_and_metadata() -> None:
    raw = _manual_cronjob()
    snapshot = copy.deepcopy(raw)

    result = build_cronjob_manual_job(raw, now=_NOW)
    result_spec = result["spec"]
    assert isinstance(result_spec, dict)
    result_spec["backoffLimit"] = 99
    template = result_spec["template"]
    assert isinstance(template, dict)
    template_spec = template["spec"]
    assert isinstance(template_spec, dict)
    containers = template_spec["containers"]
    assert isinstance(containers, list)
    assert isinstance(containers[0], dict)
    containers[0]["name"] = "mutated"
    containers[0]["env"][0]["value"] = "changed"

    metadata = result["metadata"]
    assert isinstance(metadata, dict)
    annotations = metadata["annotations"]
    assert isinstance(annotations, dict)
    annotations["team"] = "changed"
    labels = metadata["labels"]
    assert isinstance(labels, dict)
    labels["app"] = "changed"

    assert raw == snapshot


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"metadata": {}},
        {"metadata": {"name": ""}},
        {"metadata": {"name": None}, "spec": {"jobTemplate": {"spec": {"a": 1}}}},
        {"metadata": "not-a-mapping"},
    ],
)
def test_build_cronjob_manual_job_missing_name_raises(raw: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=re.escape("CronJob is missing metadata.name")):
        build_cronjob_manual_job(raw, now=_NOW)


@pytest.mark.parametrize(
    "spec",
    [
        {},
        {"jobTemplate": {}},
        {"jobTemplate": {"spec": {}}},
        {"jobTemplate": {"spec": None}},
        {"jobTemplate": {"spec": "not-a-mapping"}},
        {"jobTemplate": {"spec": []}},
        {"jobTemplate": "not-a-mapping"},
    ],
)
def test_build_cronjob_manual_job_missing_job_template_spec_raises(
    spec: dict[str, object],
) -> None:
    raw = _manual_cronjob()
    raw["spec"] = spec

    with pytest.raises(ValueError, match=re.escape("CronJob is missing spec.jobTemplate.spec")):
        build_cronjob_manual_job(raw, now=_NOW)
