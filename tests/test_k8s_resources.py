"""Tests for Kubernetes resource listing, parsing, actions and rendering."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest
from tests.fakes import (
    FakeKubeClient,
    raw_deployment,
    raw_event,
    raw_namespace,
    raw_pod,
    raw_pvc,
    raw_secret,
    raw_service,
    raw_statefulset,
)

from kuno.k8s.client import KubeApiError
from kuno.k8s.resources import (
    RESTART_ANNOTATION,
    STRATEGIC_MERGE_PATCH,
    delete_pods,
    delete_resource,
    get_pod_workload,
    get_resource_events,
    get_resource_yaml,
    is_namespace_hidden,
    list_namespace_events,
    list_namespaces,
    list_pods_for_workload,
    list_resources,
    parse_row,
    read_pod_logs,
    render_describe_text,
    render_event_details,
    render_row_details,
    resource_path,
    resource_spec,
    restart_resource,
    rollout_restart_patch,
    stream_pod_logs,
)
from kuno.models import (
    ContainerRow,
    DeploymentRow,
    EventSummary,
    ExplorerView,
    NamespaceRow,
    PodRow,
    PvcRow,
    SecretRow,
    ServiceRow,
    StatefulSetRow,
)

_NOW = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
_TLS_KIND = "kubernetes.io/tls"
_CREATED = "2025-12-31T23:55:00Z"
_PODS = "/api/v1/namespaces/payments/pods"
_METRICS = "/apis/metrics.k8s.io/v1beta1/namespaces/payments/pods"
_EVENTS = "/api/v1/namespaces/payments/events"


def _terminated_pod(exit_code: int) -> dict[str, object]:
    raw = raw_pod(ready=False)
    raw["status"] = {
        "phase": "Running",
        "containerStatuses": [
            {"name": "app", "ready": False, "state": {"terminated": {"exitCode": exit_code}}}
        ],
    }
    return raw


def _init_pod(reason: str) -> dict[str, object]:
    return raw_pod(
        init_statuses=[{"name": "init", "ready": False, "state": {"waiting": {"reason": reason}}}]
    )


_POD_STATUS_CASES = (
    ("CrashLoopBackOff", raw_pod(ready=False, waiting_reason="CrashLoopBackOff")),
    ("ImagePullBackOff", raw_pod(phase="Pending", ready=False, waiting_reason="ImagePullBackOff")),
    ("ErrImagePull", raw_pod(phase="Pending", ready=False, waiting_reason="ErrImagePull")),
    ("Terminating", raw_pod(deletion_timestamp="2025-12-31T23:59:00Z")),
    ("Pending", raw_pod(phase="Pending", ready=False)),
    ("Init:PodInitializing", _init_pod("PodInitializing")),
    (
        "Init:PodInitializing",
        raw_pod(
            phase="Pending",
            ready=False,
            waiting_reason="ImagePullBackOff",
            init_statuses=[
                {
                    "name": "init",
                    "ready": False,
                    "state": {"waiting": {"reason": "PodInitializing"}},
                }
            ],
        ),
    ),
    ("Completed", _terminated_pod(0)),
    ("Error:137", _terminated_pod(137)),
)

_COLLECTION_CASES = (
    (ExplorerView.PODS, _PODS, raw_pod(), PodRow),
    (ExplorerView.CONTAINERS, _PODS, raw_pod(), ContainerRow),
    (
        ExplorerView.DEPLOYMENTS,
        "/apis/apps/v1/namespaces/payments/deployments",
        raw_deployment(),
        DeploymentRow,
    ),
    (
        ExplorerView.STATEFULSETS,
        "/apis/apps/v1/namespaces/payments/statefulsets",
        raw_statefulset(),
        StatefulSetRow,
    ),
    (ExplorerView.SERVICES, "/api/v1/namespaces/payments/services", raw_service(), ServiceRow),
    (
        ExplorerView.PVC,
        "/api/v1/namespaces/payments/persistentvolumeclaims",
        raw_pvc(),
        PvcRow,
    ),
    (ExplorerView.SECRETS, "/api/v1/namespaces/payments/secrets", raw_secret(), SecretRow),
    (ExplorerView.NAMESPACES, "/api/v1/namespaces", raw_namespace("payments"), NamespaceRow),
)

_RESOURCE_VIEWS = tuple(view for view, _, _, _ in _COLLECTION_CASES)

_KIND_CASES = (
    (ExplorerView.PODS, "Pod"),
    (ExplorerView.CONTAINERS, "Pod"),
    (ExplorerView.DEPLOYMENTS, "Deployment"),
    (ExplorerView.STATEFULSETS, "StatefulSet"),
    (ExplorerView.SERVICES, "Service"),
    (ExplorerView.PVC, "PersistentVolumeClaim"),
    (ExplorerView.SECRETS, "Secret"),
    (ExplorerView.NAMESPACES, "Namespace"),
)

_DELETE_CASES = (
    (ExplorerView.PODS, "api-0", "/api/v1/namespaces/payments/pods/api-0"),
    (ExplorerView.DEPLOYMENTS, "api", "/apis/apps/v1/namespaces/payments/deployments/api"),
    (ExplorerView.STATEFULSETS, "db", "/apis/apps/v1/namespaces/payments/statefulsets/db"),
    (ExplorerView.SERVICES, "api-svc", "/api/v1/namespaces/payments/services/api-svc"),
    (
        ExplorerView.PVC,
        "data-0",
        "/api/v1/namespaces/payments/persistentvolumeclaims/data-0",
    ),
    (ExplorerView.SECRETS, "tls-cert", "/api/v1/namespaces/payments/secrets/tls-cert"),
)

_RESTART_CASES = (
    (ExplorerView.DEPLOYMENTS, "/apis/apps/v1/namespaces/payments/deployments/api"),
    (ExplorerView.STATEFULSETS, "/apis/apps/v1/namespaces/payments/statefulsets/db"),
)


# --- rows --------------------------------------------------------------------------


def test_parse_row_pod() -> None:
    row = parse_row(ExplorerView.PODS, raw_pod(created=_CREATED), now=_NOW)
    assert row == PodRow(
        name="api-0",
        ready_count=1,
        total_count=1,
        status="Running",
        restarts=0,
        age_seconds=300,
        containers=("app",),
        cpu_req_m=100,
        mem_req_b=128 * 1024**2,
        node="node-a",
        pod_ip="10.0.0.2",
        host_ip="192.168.1.2",
        qos_class="Burstable",
        priority="0",
        created=_CREATED,
        started=_CREATED,
        namespace="payments",
    )


@pytest.mark.parametrize(("expected", "raw"), _POD_STATUS_CASES)
def test_parse_row_pod_status(expected: str, raw: dict[str, object]) -> None:
    row = parse_row(ExplorerView.PODS, raw, now=_NOW)
    assert isinstance(row, PodRow)
    assert row.status == expected


def test_parse_row_pod_sums_usage_and_limits() -> None:
    raw = raw_pod(cpu_lim="1", mem_lim="1Gi", created=_CREATED)
    row = parse_row(
        ExplorerView.PODS,
        raw,
        now=_NOW,
        metrics={"app": {"cpu": "37m", "memory": "64Mi"}},
    )
    assert isinstance(row, PodRow)
    assert (row.cpu_use_m, row.cpu_req_m, row.cpu_lim_m) == (37, 100, 1000)
    assert (row.mem_use_b, row.mem_req_b, row.mem_lim_b) == (
        64 * 1024**2,
        128 * 1024**2,
        1024**3,
    )


def test_parse_row_pod_reports_owners_and_conditions() -> None:
    raw = raw_pod(owners=(("ReplicaSet", "api-7f2"),), created=_CREATED)
    raw["status"] = {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}
    row = parse_row(ExplorerView.PODS, raw, now=_NOW)
    assert isinstance(row, PodRow)
    assert row.owners == ("replicaset/api-7f2",)
    assert row.conditions == ("Ready: True",)


def test_parse_row_container() -> None:
    raw = raw_pod(containers=("app", "sidecar"))
    row = parse_row(ExplorerView.CONTAINERS, raw, now=_NOW)
    assert row == ContainerRow(
        name="app",
        pod="api-0",
        ready=True,
        state="Running",
        restarts=0,
        image="nginx:1.27",
        cpu_req_m=100,
        mem_req_b=128 * 1024**2,
        namespace="payments",
    )


def test_parse_row_container_in_waiting_state() -> None:
    raw = raw_pod(ready=False, waiting_reason="ImagePullBackOff")
    row = parse_row(ExplorerView.CONTAINERS, raw, now=_NOW)
    assert isinstance(row, ContainerRow)
    assert row.state == "Waiting"


def test_parse_row_deployment() -> None:
    row = parse_row(ExplorerView.DEPLOYMENTS, raw_deployment(created=_CREATED), now=_NOW)
    assert row == DeploymentRow(
        name="api",
        ready_count=2,
        desired_count=2,
        up_to_date=2,
        available=2,
        age_seconds=300,
        containers=("app",),
        cpu_req_m=100,
        mem_req_b=128 * 1024**2,
        namespace="payments",
    )


def test_parse_row_statefulset() -> None:
    row = parse_row(ExplorerView.STATEFULSETS, raw_statefulset(created=_CREATED), now=_NOW)
    assert row == StatefulSetRow(
        name="db",
        ready_count=1,
        desired_count=1,
        updated=1,
        current=1,
        age_seconds=300,
        containers=("pg",),
        cpu_req_m=250,
        mem_req_b=256 * 1024**2,
        namespace="payments",
    )


def test_parse_row_service() -> None:
    raw = raw_service(
        name="api-svc",
        svc_type="NodePort",
        cluster_ip="10.0.0.9",
        port=8080,
        selector={"b": "2", "a": "1"},
        created=_CREATED,
    )
    row = parse_row(ExplorerView.SERVICES, raw, now=_NOW)
    assert row == ServiceRow(
        name="api-svc",
        service_type="NodePort",
        cluster_ip="10.0.0.9",
        ports="8080/TCP",
        age_seconds=300,
        selector="a=1,b=2",
        namespace="payments",
    )


def test_parse_row_pvc() -> None:
    row = parse_row(ExplorerView.PVC, raw_pvc(created=_CREATED), now=_NOW)
    assert row == PvcRow(
        name="data-0",
        status="Bound",
        volume="pv-1",
        capacity="10Gi",
        access="ReadWriteOnce",
        storage_class="standard",
        age_seconds=300,
        namespace="payments",
    )


def test_parse_row_secret() -> None:
    raw = raw_secret(
        kind=_TLS_KIND,
        data={"tls.crt": "MQ==", "tls.key": "Mg=="},
        immutable=True,
        created=_CREATED,
    )
    row = parse_row(ExplorerView.SECRETS, raw, now=_NOW)
    assert row == SecretRow(
        name="tls-cert",
        secret_type=_TLS_KIND,
        data_items=2,
        immutable=True,
        age_seconds=300,
        namespace="payments",
    )


def test_parse_row_namespace_marks_current_and_hidden() -> None:
    raw = raw_namespace("kube-system", created=_CREATED)
    row = parse_row(
        ExplorerView.NAMESPACES,
        raw,
        now=_NOW,
        current_namespace="kube-system",
        hidden_patterns=["kube-*"],
    )
    assert row == NamespaceRow(
        name="kube-system",
        status="Active",
        age_seconds=300,
        current=True,
        hidden=True,
    )


@pytest.mark.parametrize("view", _RESOURCE_VIEWS)
def test_parse_row_requires_a_name(view: ExplorerView) -> None:
    assert parse_row(view, {}, now=_NOW) is None


@pytest.mark.parametrize("view", [ExplorerView.CONTEXTS])
def test_parse_row_rejects_non_resource_views(view: ExplorerView) -> None:
    with pytest.raises(ValueError, match="not Kubernetes resources"):
        parse_row(view, {}, now=_NOW)


# --- listing -----------------------------------------------------------------------


@pytest.mark.parametrize(("view", "path", "item", "expected_type"), _COLLECTION_CASES)
async def test_list_resources_each_api_view(
    view: ExplorerView, path: str, item: dict[str, object], expected_type: type[object]
) -> None:
    client = FakeKubeClient()
    client.json_routes[path] = {"metadata": {"resourceVersion": "42"}, "items": [item]}

    result = await list_resources(client, view, "payments")

    assert result.resource_version == "42"
    assert len(result.items) == 1
    assert isinstance(result.items[0], expected_type)


async def test_list_resources_contexts_reads_the_kubeconfig(isolated_env) -> None:
    client = FakeKubeClient()

    result = await list_resources(client, ExplorerView.CONTEXTS, "payments")

    assert [row.name for row in result.items] == ["prod", "staging"]
    assert result.resource_version == ""
    assert client.calls == []


async def test_list_resources_pods_fetches_metrics_concurrently() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = {"items": [raw_pod()]}
    client.json_routes[_METRICS] = {
        "items": [
            {
                "metadata": {"name": "api-0"},
                "containers": [{"name": "app", "usage": {"cpu": "37m", "memory": "64Mi"}}],
            }
        ]
    }

    result = await list_resources(client, ExplorerView.PODS, "payments")

    row = result.items[0]
    assert isinstance(row, PodRow)
    assert row.cpu_use_m == 37
    assert row.mem_use_b == 64 * 1024**2
    assert [call[1] for call in client.calls] == [_PODS, _METRICS]


@pytest.mark.parametrize("status", [403, 404])
async def test_pod_metrics_negative_cache_stops_retrying(status: int) -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = {"items": [raw_pod()]}
    client.json_routes[_METRICS] = KubeApiError("unavailable", status=status, reason="Denied")

    first = await list_resources(client, ExplorerView.PODS, "payments")
    second = await list_resources(client, ExplorerView.PODS, "payments")

    assert len(first.items) == 1
    assert len(second.items) == 1
    remaining = client.metrics_unavailable_until - time.monotonic()
    assert 55 < remaining <= 60
    assert sum(1 for call in client.calls if call[1] == _METRICS) == 1


async def test_pod_metrics_errors_do_not_arm_the_negative_cache() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = {"items": [raw_pod()]}
    client.json_routes[_METRICS] = KubeApiError("boom", status=500, reason="InternalError")

    await list_resources(client, ExplorerView.PODS, "payments")
    await list_resources(client, ExplorerView.PODS, "payments")

    assert client.metrics_unavailable_until == 0.0
    assert sum(1 for call in client.calls if call[1] == _METRICS) == 2


async def test_list_resources_skips_malformed_items(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken_selector: dict[str, object] = {"kind": "Service"}
    broken_selector["metadata"] = {"name": "bad"}
    broken_selector["spec"] = {"selector": {1: "x", "app": "y"}}
    client = FakeKubeClient()
    client.json_routes["/api/v1/namespaces/payments/services"] = {
        "items": [42, {"kind": "Service"}, broken_selector, raw_service("good")],
    }

    with caplog.at_level("WARNING"):
        result = await list_resources(client, ExplorerView.SERVICES, "payments")

    assert [row.name for row in result.items] == ["good"]
    assert "Skipping malformed services bad" in caplog.text


async def test_list_resources_hides_globbed_namespaces_but_keeps_current() -> None:
    client = FakeKubeClient()
    client.json_routes["/api/v1/namespaces"] = {
        "items": [
            raw_namespace("kube-system"),
            raw_namespace("kube-public"),
            raw_namespace("payments"),
        ]
    }

    result = await list_resources(
        client,
        ExplorerView.NAMESPACES,
        "payments",
        current_namespace="kube-system",
        hidden_patterns=["kube-*"],
    )

    assert [row.name for row in result.items] == ["kube-system", "payments"]
    current = result.items[0]
    assert isinstance(current, NamespaceRow)
    assert current.current is True
    assert current.hidden is True


async def test_list_resources_can_show_hidden_namespaces() -> None:
    client = FakeKubeClient()
    client.json_routes["/api/v1/namespaces"] = {
        "items": [raw_namespace("kube-system"), raw_namespace("payments")],
    }

    result = await list_resources(
        client,
        ExplorerView.NAMESPACES,
        "payments",
        hidden_patterns=["kube-*"],
        show_hidden=True,
    )

    assert [row.name for row in result.items] == ["kube-system", "payments"]


async def test_list_resources_containers_for_one_pod() -> None:
    client = FakeKubeClient()
    client.json_routes[f"{_PODS}/api-0"] = raw_pod(containers=("app", "sidecar"))

    result = await list_resources(
        client, ExplorerView.CONTAINERS, "payments", container_pod_name="api-0"
    )

    assert [row.name for row in result.items] == ["app", "sidecar"]
    assert all(isinstance(row, ContainerRow) for row in result.items)


async def test_list_resources_containers_for_every_pod() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = {
        "items": [raw_pod(), raw_pod("web", containers=("web",))],
    }

    result = await list_resources(client, ExplorerView.CONTAINERS, "payments")

    pods = [row.pod for row in result.items if isinstance(row, ContainerRow)]
    assert pods == ["api-0", "web"]


async def test_list_namespaces_keeps_protected_names() -> None:
    client = FakeKubeClient()
    client.json_routes["/api/v1/namespaces"] = {
        "items": [
            raw_namespace("kube-system"),
            raw_namespace("kube-public"),
            raw_namespace("payments"),
        ]
    }

    protected = await list_namespaces(client, hidden_patterns=["kube-*"], protected=["kube-system"])
    hidden = await list_namespaces(client, hidden_patterns=["kube-*"])

    assert protected == ["kube-system", "payments"]
    assert hidden == ["payments"]


async def test_list_namespaces_returns_every_name_by_default() -> None:
    client = FakeKubeClient()
    client.json_routes["/api/v1/namespaces"] = {
        "items": [raw_namespace("b"), raw_namespace("a"), {"metadata": {}}],
    }
    assert await list_namespaces(client) == ["a", "b"]


# --- events ------------------------------------------------------------------------


@pytest.mark.parametrize(("view", "kind"), _KIND_CASES)
async def test_get_resource_events_uses_the_real_kind(view: ExplorerView, kind: str) -> None:
    client = FakeKubeClient()
    client.json_routes[_EVENTS] = {"items": [raw_event()]}

    events = await get_resource_events(client, view, "payments", "obj")

    assert [event.name for event in events] == ["evt-1"]
    assert client.calls[0] == (
        "GET_JSON",
        _EVENTS,
        {"fieldSelector": f"involvedObject.name=obj,involvedObject.kind={kind}"},
    )


async def test_list_namespace_events_sorts_oldest_first() -> None:
    now = datetime.now(UTC)
    recent = (now - timedelta(minutes=1)).isoformat()
    older = (now - timedelta(minutes=10)).isoformat()
    client = FakeKubeClient()
    client.json_routes[_EVENTS] = {
        "items": [
            raw_event("b-pod", ts=recent),
            raw_event("a-pod", ts=older),
            raw_event("c-pod", ts=older),
        ]
    }

    events = await list_namespace_events(client, "payments")

    assert [event.name for event in events] == ["a-pod", "c-pod", "b-pod"]
    assert client.calls[0] == ("GET_JSON", _EVENTS, None)


async def test_list_namespace_events_skips_unusable_items() -> None:
    client = FakeKubeClient()
    client.json_routes[_EVENTS] = {
        "items": [{"reason": "NoMetadata"}, {"metadata": {"name": "kept"}, "reason": "Pulled"}],
    }

    events = await list_namespace_events(client, "payments")

    assert events == [
        EventSummary(
            name="kept",
            event_type="Normal",
            reason="Pulled",
            message="",
            age_seconds=0,
            object_kind="",
            object_name="",
            count=1,
        )
    ]


# --- manifests and actions ---------------------------------------------------------


async def test_get_resource_yaml_preserves_key_order() -> None:
    raw: dict[str, object] = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "api-0"},
        "zebra": 1,
    }
    client = FakeKubeClient()
    client.json_routes[f"{_PODS}/api-0"] = raw

    text = await get_resource_yaml(client, ExplorerView.PODS, "payments", "api-0")

    lines = text.splitlines()
    assert lines[0] == "apiVersion: v1"
    assert lines[1] == "kind: Pod"
    assert lines[-1] == "zebra: 1"


@pytest.mark.parametrize(("view", "name", "path"), _DELETE_CASES)
async def test_delete_resource_paths(view: ExplorerView, name: str, path: str) -> None:
    client = FakeKubeClient()
    await delete_resource(client, view, "payments", name)
    assert client.deletes == [path]


@pytest.mark.parametrize("view", [ExplorerView.CONTAINERS, ExplorerView.NAMESPACES])
async def test_delete_resource_rejects_non_deletable_views(view: ExplorerView) -> None:
    client = FakeKubeClient()
    with pytest.raises(ValueError, match="Delete is not supported"):
        await delete_resource(client, view, "payments", "x")


def _annotation_stamp(body: dict[str, object]) -> str:
    spec = body["spec"]
    assert isinstance(spec, dict)
    template = spec["template"]
    assert isinstance(template, dict)
    metadata = template["metadata"]
    assert isinstance(metadata, dict)
    annotations = metadata["annotations"]
    assert isinstance(annotations, dict)
    stamp = annotations[RESTART_ANNOTATION]
    assert isinstance(stamp, str)
    return stamp


def test_rollout_restart_patch_uses_a_fixed_timestamp() -> None:
    stamp = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    assert rollout_restart_patch(stamp) == {
        "spec": {"template": {"metadata": {"annotations": {RESTART_ANNOTATION: stamp.isoformat()}}}}
    }


@pytest.mark.parametrize(("view", "path"), _RESTART_CASES)
async def test_restart_resource_patches_with_strategic_merge(view: ExplorerView, path: str) -> None:
    client = FakeKubeClient()
    await restart_resource(
        client, view, "payments", "db" if view is ExplorerView.STATEFULSETS else "api"
    )

    patched_path, body, content_type = client.patches[0]
    assert patched_path == path
    assert content_type == STRATEGIC_MERGE_PATCH
    stamp = _annotation_stamp(body)
    assert datetime.fromisoformat(stamp).tzinfo is not None


@pytest.mark.parametrize("view", [ExplorerView.PODS, ExplorerView.SERVICES])
async def test_restart_resource_rejects_non_restartable_views(view: ExplorerView) -> None:
    client = FakeKubeClient()
    with pytest.raises(ValueError, match="Restart is not supported"):
        await restart_resource(client, view, "payments", "x")


async def test_delete_pods_collects_per_pod_outcomes() -> None:
    client = FakeKubeClient()
    client.delete_errors[f"{_PODS}/bad"] = KubeApiError("boom", status=500)

    result = await delete_pods(client, "payments", ["b-pod", "bad", "a-pod", "a-pod", ""])

    assert result.deleted == ("a-pod", "b-pod")
    assert result.failed == (("bad", "boom"),)
    assert sorted(client.deletes) == [f"{_PODS}/a-pod", f"{_PODS}/b-pod", f"{_PODS}/bad"]


async def test_delete_pods_without_names_is_a_noop() -> None:
    client = FakeKubeClient()
    result = await delete_pods(client, "payments", [])
    assert result.deleted == ()
    assert result.failed == ()
    assert client.calls == []


# --- logs --------------------------------------------------------------------------


async def test_read_pod_logs_uses_the_default_limit() -> None:
    client = FakeKubeClient()
    client.text_routes[f"{_PODS}/api-0/log"] = "first\nsecond\n"

    text = await read_pod_logs(client, "payments", "api-0")

    assert text == "first\nsecond\n"
    assert client.calls[0] == (
        "GET_TEXT",
        f"{_PODS}/api-0/log",
        {
            "follow": "false",
            "timestamps": "false",
            "tailLines": "500",
            "limitBytes": "5242880",
        },
    )


async def test_read_pod_logs_forwards_the_options() -> None:
    client = FakeKubeClient()
    client.text_routes[f"{_PODS}/api-0/log"] = ""

    await read_pod_logs(
        client,
        "payments",
        "api-0",
        container_name="app",
        tail_lines=10,
        since_seconds=90,
        timestamps=True,
        limit_bytes=None,
    )

    assert client.calls[0][2] == {
        "follow": "false",
        "timestamps": "true",
        "container": "app",
        "sinceSeconds": "90",
        "tailLines": "10",
    }


async def test_stream_pod_logs_follows_the_pod() -> None:
    client = FakeKubeClient()
    client.log_streams[f"{_PODS}/api-0/log"] = ["one", "two"]

    lines = [line async for line in stream_pod_logs(client, "payments", "api-0", tail_lines=5)]

    assert lines == ["one", "two"]
    assert client.stream_calls == [
        (f"{_PODS}/api-0/log", {"follow": "true", "timestamps": "false", "tailLines": "5"})
    ]


# --- workload lookups --------------------------------------------------------------


async def test_list_pods_for_workload_selects_by_match_labels() -> None:
    client = FakeKubeClient()
    client.json_routes["/apis/apps/v1/namespaces/payments/deployments/api"] = raw_deployment("api")
    client.json_routes[_PODS] = {"items": [raw_pod("api-1"), raw_pod("api-0"), {"metadata": {}}]}

    names = await list_pods_for_workload(client, "payments", ExplorerView.DEPLOYMENTS, "api")

    assert names == ["api-0", "api-1"]
    assert client.calls[1] == ("GET_JSON", _PODS, {"labelSelector": "app=api"})


async def test_list_pods_for_workload_without_selector_returns_early() -> None:
    client = FakeKubeClient()
    client.json_routes["/apis/apps/v1/namespaces/payments/deployments/api"] = raw_deployment(
        "api", selector={}
    )

    assert await list_pods_for_workload(client, "payments", ExplorerView.DEPLOYMENTS, "api") == []
    assert len(client.calls) == 1


async def test_get_pod_workload_follows_a_replicaset_to_its_deployment() -> None:
    client = FakeKubeClient()
    client.json_routes[f"{_PODS}/api-7f2"] = raw_pod("api-7f2", owners=(("ReplicaSet", "api-abc"),))
    client.json_routes["/apis/apps/v1/namespaces/payments/replicasets/api-abc"] = {
        "metadata": {
            "name": "api-abc",
            "ownerReferences": [{"kind": "Deployment", "name": "api", "controller": True}],
        }
    }

    workload = await get_pod_workload(client, "payments", "api-7f2")

    assert workload == (ExplorerView.DEPLOYMENTS, "api")


@pytest.mark.parametrize(
    ("kind", "name", "expected"),
    [
        ("Deployment", "api", (ExplorerView.DEPLOYMENTS, "api")),
        ("StatefulSet", "db", (ExplorerView.STATEFULSETS, "db")),
        ("Job", "migration", (ExplorerView.JOBS, "migration")),
        ("DaemonSet", "fluentd", (ExplorerView.DAEMONSETS, "fluentd")),
        ("Node", "node-1", None),
    ],
)
async def test_get_pod_workload_reads_direct_owners(
    kind: str, name: str, expected: tuple[ExplorerView, str] | None
) -> None:
    client = FakeKubeClient()
    client.json_routes[f"{_PODS}/pod-1"] = raw_pod("pod-1", owners=((kind, name),))
    assert await get_pod_workload(client, "payments", "pod-1") == expected


async def test_get_pod_workload_ignores_uncontrolled_owners() -> None:
    raw = raw_pod("pod-1")
    raw["metadata"] = {
        "name": "pod-1",
        "ownerReferences": [{"kind": "Deployment", "name": "api", "controller": False}],
    }
    client = FakeKubeClient()
    client.json_routes[f"{_PODS}/pod-1"] = raw
    assert await get_pod_workload(client, "payments", "pod-1") is None


async def test_get_pod_workload_rejects_a_replicaset_without_deployment() -> None:
    client = FakeKubeClient()
    client.json_routes[f"{_PODS}/pod-1"] = raw_pod("pod-1", owners=(("ReplicaSet", "api-abc"),))
    client.json_routes["/apis/apps/v1/namespaces/payments/replicasets/api-abc"] = {
        "metadata": {"name": "api-abc", "ownerReferences": [{"kind": "Job", "name": "j"}]}
    }
    assert await get_pod_workload(client, "payments", "pod-1") is None


# --- rendering ---------------------------------------------------------------------


def test_render_row_details_for_a_workload() -> None:
    row = DeploymentRow(
        name="api",
        ready_count=2,
        desired_count=2,
        up_to_date=2,
        available=2,
        age_seconds=120,
        containers=("app", "sidecar"),
        cpu_req_m=250,
        mem_req_b=256 * 1024**2,
    )
    assert render_row_details(row) == (
        "deployment/api\n"
        "ready       2/2\n"
        "up-to-date  2\n"
        "available   2\n"
        "age         2m\n"
        "containers  app, sidecar\n"
        "cpu         req 250m\n"
        "memory      req 256Mi"
    )


def test_render_row_details_for_a_pod_includes_containers() -> None:
    row = PodRow(
        name="api-0",
        ready_count=1,
        total_count=1,
        status="Running",
        restarts=0,
        age_seconds=60,
        containers=("app",),
        cpu_req_m=100,
        mem_req_b=128 * 1024**2,
        node="node-a",
        pod_ip="10.0.0.2",
        host_ip="192.168.1.2",
        qos_class="Burstable",
        priority="0",
        created="2026-01-01T00:00:00Z",
        started="2026-01-01T00:00:00Z",
    )
    assert render_row_details(row, raw_pod()) == (
        "pod/api-0\n"
        "status      Running\n"
        "ready       1/1\n"
        "restarts    0\n"
        "age         1m\n"
        "node        node-a\n"
        "pod ip      10.0.0.2\n"
        "host ip     192.168.1.2\n"
        "qos         Burstable\n"
        "priority    0\n"
        "containers  app\n"
        "cpu         -/100m  lim -\n"
        "memory      -/128Mi  lim -\n"
        "created     2026-01-01T00:00:00Z\n"
        "started     2026-01-01T00:00:00Z\n"
        "conditions  -\n"
        "owners      -\n"
        "\n"
        "containers\n"
        "app\n"
        "  state     Running\n"
        "  ready     yes\n"
        "  restarts  0\n"
        "  image     nginx:1.27\n"
        "  cpu       req 100m  lim -\n"
        "  memory    req 128Mi  lim -"
    )


def test_render_row_details_without_raw_pod_skips_containers() -> None:
    row = PodRow(
        name="api-0",
        ready_count=1,
        total_count=1,
        status="Running",
        restarts=0,
        age_seconds=60,
        containers=("app",),
    )
    text = render_row_details(row)
    assert text.startswith("pod/api-0\n")
    assert "containers\napp" not in text


def test_render_row_details_marks_namespace_flags() -> None:
    row = NamespaceRow(
        name="kube-system",
        status="Active",
        age_seconds=3600,
        current=True,
        hidden=True,
    )
    assert render_row_details(row) == (
        "namespace/kube-system\nstatus   Active\nage      1h\ncurrent  yes\nhidden   yes"
    )


def test_render_describe_text_summarises_a_pod() -> None:
    raw: dict[str, object] = {
        "kind": "Pod",
        "metadata": {
            "name": "api-0",
            "namespace": "payments",
            "labels": {"tier": "web", "app": "api"},
            "annotations": {"note": "x" * 100},
        },
        "spec": {
            "replicas": 2,
            "selector": {"matchLabels": {"app": "api"}},
            "containers": [
                {
                    "name": "app",
                    "image": "nginx:1.27",
                    "resources": {
                        "requests": {"cpu": "100m", "memory": "128Mi"},
                        "limits": {"cpu": "1"},
                    },
                    "ports": [{"containerPort": 80}],
                }
            ],
        },
        "status": {
            "phase": "Running",
            "podIP": "10.0.0.2",
            "conditions": [{"type": "Ready", "status": "True"}],
        },
    }

    lines = render_describe_text(raw).splitlines()

    assert lines[0] == "Name:        api-0"
    assert lines[1] == "Namespace:   payments"
    assert lines[2].startswith("Age:         ")
    assert lines[3:] == [
        "Labels:",
        "  app=api",
        "  tier=web",
        "Annotations:",
        f"  note={_short('x' * 100)}",
        "Containers:",
        "  app: nginx:1.27",
        "    requests: cpu=100m, memory=128Mi",
        "    limits: cpu=1",
        "    ports: 80",
        "Replicas:    2",
        "Selector:    app=api",
        "Phase:       Running",
        "Pod IP: 10.0.0.2",
        "Conditions:",
        "  Ready: True",
    ]


def test_render_describe_text_defaults_missing_fields() -> None:
    lines = render_describe_text({}).splitlines()
    assert lines[0] == "Name:        -"
    assert lines[1] == "Namespace:   -"
    assert lines[2].startswith("Age:         ")


def _short(text: str) -> str:
    return f"{text[:77]}..."


def test_render_event_details() -> None:
    event = EventSummary(
        name="evt-1",
        event_type="Warning",
        reason="BackOff",
        message="  restarting container  ",
        age_seconds=125,
        object_kind="Pod",
        object_name="api-0",
        count=3,
    )
    assert render_event_details(event) == (
        "Warning  BackOff  (2m)\nobject: Pod/api-0\ncount: 3\nname: evt-1\n\nrestarting container"
    )


def test_render_event_details_without_a_message() -> None:
    event = EventSummary(
        name="evt-2",
        event_type="Normal",
        reason="Pulled",
        message="",
        age_seconds=0,
        object_kind="Pod",
        object_name="api-0",
        count=1,
    )
    assert render_event_details(event).endswith("\n\n-")


# --- specs -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("view", "namespace", "name", "expected"),
    [
        (ExplorerView.PODS, "payments", None, "/api/v1/namespaces/payments/pods"),
        (ExplorerView.PODS, "payments", "api-0", "/api/v1/namespaces/payments/pods/api-0"),
        (ExplorerView.PODS, None, None, "/api/v1/pods"),
        (ExplorerView.NAMESPACES, "payments", None, "/api/v1/namespaces"),
        (ExplorerView.NAMESPACES, None, "payments", "/api/v1/namespaces/payments"),
        (ExplorerView.DEPLOYMENTS, None, None, "/apis/apps/v1/deployments"),
    ],
)
def test_resource_path(
    view: ExplorerView, namespace: str | None, name: str | None, expected: str
) -> None:
    assert resource_path(resource_spec(view), namespace, name) == expected


def test_resource_spec_rejects_non_resource_views() -> None:
    with pytest.raises(ValueError, match="not a Kubernetes resource"):
        resource_spec(ExplorerView.CONTEXTS)


@pytest.mark.parametrize(
    ("name", "patterns", "expected"),
    [
        ("kube-system", ["kube-*"], True),
        ("payments", ["kube-*"], False),
        ("kube-system", [], False),
        ("payments", ["payments", "default"], True),
        ("payments", ["pay*"], True),
    ],
)
def test_is_namespace_hidden(name: str, patterns: list[str], expected: bool) -> None:
    assert is_namespace_hidden(name, patterns) is expected
