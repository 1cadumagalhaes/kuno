"""Parsers for Kubernetes workload resources (Jobs, CronJobs, DaemonSets, ReplicaSets).

Parsers work over raw API JSON mappings and return the frozen rows from
:mod:`kuno.models`; malformed items yield ``None`` or default values instead of
raising. This module deliberately avoids importing :mod:`kuno.k8s.resources` so
the resource layer can depend on it without an import cycle.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from kuno.k8s.quantities import (
    format_age,
    format_cpu,
    format_memory,
    parse_cpu_millicores,
    parse_iso_age_seconds,
    parse_memory_bytes,
)
from kuno.models import CronJobRow, DaemonSetRow, JobRow, ReplicaSetRow

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

MAX_SELECTOR = 40


def _map(value: object) -> Mapping[str, object]:
    """Zero-copy view of a decoded JSON object (JSON keys are strings)."""
    if isinstance(value, Mapping):
        return cast("Mapping[str, object]", value)
    return {}


def _seq(value: object) -> list[object]:
    """Zero-copy view of a decoded JSON array."""
    if isinstance(value, list):
        return cast("list[object]", value)
    return []


def _get(obj: object, *keys: str) -> object:
    """Walk nested mapping keys, yielding ``None`` when any step is missing."""
    current = obj
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _str(value: object, default: str | None = None) -> str | None:
    return value if isinstance(value, str) and value else default


def _int(value: object, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _text(value: object, default: str = "-") -> str:
    text = _str(value)
    return default if text is None else text


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _moment(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def _phase_seconds(start: object, end: object, now: datetime) -> int | None:
    """Whole seconds between ``start`` and ``end`` (or ``now``), clamped at zero."""
    start_moment = _moment(start)
    if start_moment is None:
        return None
    end_moment = _moment(end)
    return parse_iso_age_seconds(start_moment, now if end_moment is None else end_moment)


def _selector_text(selector: Mapping[str, object]) -> str:
    pairs = [f"{key}={value}" for key, value in sorted(selector.items()) if isinstance(value, str)]
    return "-" if not pairs else _short(",".join(pairs), MAX_SELECTOR)


def _containers(raw: Mapping[str, object], *path: str) -> list[Mapping[str, object]]:
    return [_map(item) for item in _seq(_get(raw, *path, "containers"))]


def _names(containers: Sequence[Mapping[str, object]]) -> tuple[str, ...]:
    names = (_str(container.get("name")) for container in containers)
    return tuple(name for name in names if name is not None)


def _sum(
    sources: Sequence[Mapping[str, object]],
    key: str,
    parser: Callable[[object], int | None],
) -> int | None:
    """Sum one resource quantity across containers (``None`` when nobody sets it)."""
    total = 0
    found = False
    for source in sources:
        parsed = parser(source.get(key))
        if parsed is not None:
            total += parsed
            found = True
    return total if found else None


def _controller_owner(raw: Mapping[str, object]) -> str:
    for entry in _seq(_get(raw, "metadata", "ownerReferences")):
        owner = _map(entry)
        if owner.get("controller") is False:
            continue
        kind, name = _str(owner.get("kind")), _str(owner.get("name"))
        if kind is not None and name is not None:
            return f"{kind.lower()}/{name}"
    return "-"


def _job_status(
    spec: Mapping[str, object],
    status: Mapping[str, object],
    completions: int,
    succeeded: int,
    active: int,
) -> str:
    if spec.get("suspend") is True:
        return "Suspended"
    for entry in _seq(status.get("conditions")):
        condition = _map(entry)
        condition_type = condition.get("type")
        if condition.get("status") != "True":
            continue
        if condition_type == "Complete":
            return "Complete"
        if condition_type == "Failed":
            return "Failed"
    if active > 0:
        return "Running"
    if succeeded >= completions:
        return "Complete"
    return "Pending"


def parse_job(raw: Mapping[str, object], now: datetime) -> JobRow | None:
    """Parse one Job into a :class:`JobRow`, or ``None`` when unnamed."""
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    spec, status = _map(raw.get("spec")), _map(raw.get("status"))
    completions_value = spec.get("completions")
    completions = (
        completions_value
        if isinstance(completions_value, int) and not isinstance(completions_value, bool)
        else 1
    )
    succeeded = _int(status.get("succeeded"))
    active = _int(status.get("active"))
    return JobRow(
        name=name,
        succeeded=succeeded,
        completions=completions,
        active=active,
        failed=_int(status.get("failed")),
        status=_job_status(spec, status, completions, succeeded, active),
        duration_seconds=_phase_seconds(status.get("startTime"), status.get("completionTime"), now),
        age_seconds=parse_iso_age_seconds(_get(raw, "metadata", "creationTimestamp"), now),
        containers=_names(_containers(raw, "spec", "template", "spec")),
        selector=_selector_text(_map(_get(raw, "spec", "selector", "matchLabels"))),
        owner=_controller_owner(raw),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def parse_cronjob(raw: Mapping[str, object], now: datetime) -> CronJobRow | None:
    """Parse one CronJob into a :class:`CronJobRow`, or ``None`` when unnamed."""
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    spec, status = _map(raw.get("spec")), _map(raw.get("status"))
    return CronJobRow(
        name=name,
        schedule=_text(spec.get("schedule")),
        suspended=spec.get("suspend") is True,
        active=len(_seq(status.get("active"))),
        last_schedule_seconds=parse_iso_age_seconds(status.get("lastScheduleTime"), now),
        age_seconds=parse_iso_age_seconds(_get(raw, "metadata", "creationTimestamp"), now),
        concurrency_policy=_text(spec.get("concurrencyPolicy"), "Allow"),
        containers=_names(_containers(raw, "spec", "jobTemplate", "spec", "template", "spec")),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def parse_daemonset(raw: Mapping[str, object], now: datetime) -> DaemonSetRow | None:
    """Parse one DaemonSet into a :class:`DaemonSetRow`, or ``None`` when unnamed."""
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    status = _map(raw.get("status"))
    containers = _containers(raw, "spec", "template", "spec")
    requests = [_map(_get(container, "resources", "requests")) for container in containers]
    return DaemonSetRow(
        name=name,
        desired=_int(status.get("desiredNumberScheduled")),
        current=_int(status.get("currentNumberScheduled")),
        ready=_int(status.get("numberReady")),
        up_to_date=_int(status.get("updatedNumberScheduled")),
        available=_int(status.get("numberAvailable")),
        age_seconds=parse_iso_age_seconds(_get(raw, "metadata", "creationTimestamp"), now),
        containers=_names(containers),
        node_selector=_selector_text(_map(_get(raw, "spec", "template", "spec", "nodeSelector"))),
        cpu_req_m=_sum(requests, "cpu", parse_cpu_millicores),
        mem_req_b=_sum(requests, "memory", parse_memory_bytes),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def parse_replicaset(raw: Mapping[str, object], now: datetime) -> ReplicaSetRow | None:
    """Parse one ReplicaSet into a :class:`ReplicaSetRow`, or ``None`` when unnamed."""
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    spec, status = _map(raw.get("spec")), _map(raw.get("status"))
    replicas = spec.get("replicas")
    desired = replicas if isinstance(replicas, int) and not isinstance(replicas, bool) else 1
    return ReplicaSetRow(
        name=name,
        desired=desired,
        current=_int(status.get("replicas")),
        ready=_int(status.get("readyReplicas")),
        owner=_controller_owner(raw),
        age_seconds=parse_iso_age_seconds(_get(raw, "metadata", "creationTimestamp"), now),
        containers=_names(_containers(raw, "spec", "template", "spec")),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def _job_fields(row: JobRow) -> list[tuple[str, str]]:
    suffix = "" if row.completions is None else f"/{row.completions}"
    return [
        ("status", row.status),
        ("succeeded", f"{row.succeeded}{suffix}"),
        ("active", str(row.active)),
        ("failed", str(row.failed)),
        ("duration", format_age(row.duration_seconds)),
        ("age", format_age(row.age_seconds)),
        ("containers", ", ".join(row.containers) or "-"),
        ("selector", row.selector),
        ("owner", row.owner),
        ("namespace", row.namespace or "-"),
    ]


def _cronjob_fields(row: CronJobRow) -> list[tuple[str, str]]:
    return [
        ("schedule", row.schedule),
        ("suspended", "yes" if row.suspended else "no"),
        ("active", str(row.active)),
        ("last schedule", format_age(row.last_schedule_seconds)),
        ("concurrency policy", row.concurrency_policy),
        ("age", format_age(row.age_seconds)),
        ("containers", ", ".join(row.containers) or "-"),
        ("namespace", row.namespace or "-"),
    ]


def _daemonset_fields(row: DaemonSetRow) -> list[tuple[str, str]]:
    return [
        ("desired", str(row.desired)),
        ("current", str(row.current)),
        ("ready", str(row.ready)),
        ("up-to-date", str(row.up_to_date)),
        ("available", str(row.available)),
        ("age", format_age(row.age_seconds)),
        ("containers", ", ".join(row.containers) or "-"),
        ("node selector", row.node_selector),
        ("cpu", f"req {format_cpu(row.cpu_req_m)}"),
        ("memory", f"req {format_memory(row.mem_req_b)}"),
        ("namespace", row.namespace or "-"),
    ]


def _replicaset_fields(row: ReplicaSetRow) -> list[tuple[str, str]]:
    return [
        ("desired", str(row.desired)),
        ("current", str(row.current)),
        ("ready", str(row.ready)),
        ("owner", row.owner),
        ("age", format_age(row.age_seconds)),
        ("containers", ", ".join(row.containers) or "-"),
        ("namespace", row.namespace or "-"),
    ]


def workload_detail_fields(
    row: JobRow | CronJobRow | DaemonSetRow | ReplicaSetRow,
) -> list[tuple[str, str]]:
    """The label/value pairs shown in the detail pane of a workload row."""
    match row:
        case JobRow():
            return _job_fields(row)
        case CronJobRow():
            return _cronjob_fields(row)
        case DaemonSetRow():
            return _daemonset_fields(row)
        case ReplicaSetRow():
            return _replicaset_fields(row)
    return []


def _string_map(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    return {
        key: item for key, item in value.items() if isinstance(key, str) and isinstance(item, str)
    }


def build_cronjob_manual_job(
    raw_cronjob: Mapping[str, object], *, now: datetime | None = None
) -> dict[str, object]:
    """Build the manual Job manifest a CronJob template spawns."""
    cronjob_name = _get(raw_cronjob, "metadata", "name")
    if not isinstance(cronjob_name, str) or not cronjob_name:
        raise ValueError("CronJob is missing metadata.name")
    job_spec = _get(raw_cronjob, "spec", "jobTemplate", "spec")
    if not isinstance(job_spec, Mapping) or not job_spec:
        raise ValueError("CronJob is missing spec.jobTemplate.spec")
    moment = datetime.now(UTC) if now is None else now
    timestamp = int(moment.timestamp())
    prefix = cronjob_name[:42].rstrip("-") or "job"
    job_name = f"{prefix}-manual-{timestamp}"
    annotations = _string_map(_get(raw_cronjob, "spec", "jobTemplate", "metadata", "annotations"))
    annotations["cronjob.kubernetes.io/instantiate"] = "manual"
    labels = _string_map(_get(raw_cronjob, "spec", "jobTemplate", "metadata", "labels"))
    metadata: dict[str, object] = {"name": job_name, "annotations": annotations}
    namespace = _str(_get(raw_cronjob, "metadata", "namespace"))
    if namespace is not None:
        metadata["namespace"] = namespace
    if labels:
        metadata["labels"] = labels
    uid = _str(_get(raw_cronjob, "metadata", "uid"))
    if uid is not None:
        metadata["ownerReferences"] = [
            {
                "apiVersion": "batch/v1",
                "kind": "CronJob",
                "name": cronjob_name,
                "uid": uid,
                "controller": True,
                "blockOwnerDeletion": True,
            }
        ]
    copied_spec = copy.deepcopy(dict(job_spec))
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": metadata,
        "spec": copied_spec,
    }
