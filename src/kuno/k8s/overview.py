"""Cluster overview aggregation over the existing listing helpers.

The overview is one pass of three concurrent listings (pods, nodes, events) folded
into a :class:`~kuno.models.ClusterOverview`. Nothing here imports UI code: the
aggregation is pure data, so it stays testable without a terminal.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kuno.k8s.client import KubeApiError
from kuno.k8s.resources import list_events_with_version, list_resources
from kuno.models import ClusterOverview, EventSummary, ExplorerView, NodeRow, PodRow

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kuno.k8s.resources import KubeTransport, ListResult, ResourceRow

MAX_RECENT_WARNINGS = 12

_FAILED_PHASES = frozenset(
    {
        "Failed",
        "Error",
        "CrashLoopBackOff",
        "Evicted",
        "OOMKilled",
        "ImagePullBackOff",
        "ErrImagePull",
    }
)
_SUCCEEDED_PHASES = frozenset({"Succeeded", "Completed"})


@dataclass(frozen=True, slots=True)
class _NodeStats:
    """Node counts and summed capacity/usage, plus why they are missing."""

    total: int | None = None
    ready: int = 0
    not_ready: int = 0
    cpu_use_m: int | None = None
    cpu_cap_m: int | None = None
    mem_use_b: int | None = None
    mem_cap_b: int | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class _WarningStats:
    """Warning events across the selected namespaces."""

    total: int = 0
    recent: tuple[EventSummary, ...] = ()
    note: str | None = None


@dataclass(frozen=True, slots=True)
class _PodCounts:
    """Pods bucketed by the phase (or failure reason) shown in the listing."""

    total: int = 0
    running: int = 0
    pending: int = 0
    failed: int = 0
    succeeded: int = 0
    other: int = 0


def _sum_optional(values: Iterable[int | None]) -> int | None:
    """Sum the known values, or ``None`` when every value is unknown."""
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _rows(result: ListResult[ResourceRow] | BaseException) -> list[ResourceRow]:
    """The listed rows, re-raising an unexpected failure."""
    if isinstance(result, BaseException):
        raise result
    return list(result.items)


def _node_stats(result: ListResult[ResourceRow] | BaseException) -> _NodeStats:
    """Fold the node listing into counts and summed capacity/usage."""
    if isinstance(result, KubeApiError):
        note = (
            f"Nodes: permission denied ({result.status})"
            if result.status == 403
            else f"Nodes: unavailable ({result.status or result.message})"
        )
        return _NodeStats(note=note)
    rows = [row for row in _rows(result) if isinstance(row, NodeRow)]
    total = len(rows)
    ready = sum(1 for row in rows if row.status.startswith("Ready"))
    cpu_use_m = _sum_optional(row.cpu_use_m for row in rows)
    mem_use_b = _sum_optional(row.mem_use_b for row in rows)
    note = (
        "Node metrics unavailable"
        if total > 0 and cpu_use_m is None and mem_use_b is None
        else None
    )
    return _NodeStats(
        total=total,
        ready=ready,
        not_ready=total - ready,
        cpu_use_m=cpu_use_m,
        cpu_cap_m=_sum_optional(row.cpu_cap_m for row in rows),
        mem_use_b=mem_use_b,
        mem_cap_b=_sum_optional(row.mem_cap_b for row in rows),
        note=note,
    )


def _warning_stats(result: tuple[list[EventSummary], str] | BaseException) -> _WarningStats:
    """Warning events, newest first and capped for display."""
    if isinstance(result, KubeApiError):
        return _WarningStats(note=f"Events: unavailable ({result.status or result.message})")
    if isinstance(result, BaseException):
        raise result
    events, _resource_version = result
    warnings = [event for event in events if event.event_type == "Warning"]
    warnings.sort(
        key=lambda event: (
            event.age_seconds is None,
            event.age_seconds or 0,
            event.name,
        )
    )
    return _WarningStats(total=len(warnings), recent=tuple(warnings[:MAX_RECENT_WARNINGS]))


def _pod_counts(rows: Sequence[PodRow]) -> _PodCounts:
    """Bucket pods by the status the listing shows."""
    buckets = {"running": 0, "pending": 0, "failed": 0, "succeeded": 0, "other": 0}
    for row in rows:
        status = row.status
        if status == "Running":
            buckets["running"] += 1
        elif status == "Pending":
            buckets["pending"] += 1
        elif status.startswith("Init:"):
            detail = status.removeprefix("Init:")
            if detail in _FAILED_PHASES or detail.startswith("Error"):
                buckets["failed"] += 1
            else:
                buckets["pending"] += 1
        elif status in _FAILED_PHASES:
            buckets["failed"] += 1
        elif status in _SUCCEEDED_PHASES:
            buckets["succeeded"] += 1
        else:
            buckets["other"] += 1
    return _PodCounts(
        total=len(rows),
        running=buckets["running"],
        pending=buckets["pending"],
        failed=buckets["failed"],
        succeeded=buckets["succeeded"],
        other=buckets["other"],
    )


async def fetch_overview(
    client: KubeTransport,
    *,
    context: str,
    namespace: str,
    all_namespaces: bool = False,
) -> ClusterOverview:
    """Aggregate nodes, pods and events into one cluster overview.

    Only node and event failures degrade to notes; a pod listing failure is raised.
    """
    list_ns = None if all_namespaces else namespace
    pods_res, nodes_res, events_res = await asyncio.gather(
        list_resources(client, ExplorerView.PODS, list_ns),
        list_resources(client, ExplorerView.NODES, None),
        list_events_with_version(client, list_ns),
        return_exceptions=True,
    )
    pod_rows = [row for row in _rows(pods_res) if isinstance(row, PodRow)]
    nodes = _node_stats(nodes_res)
    warnings = _warning_stats(events_res)
    pods = _pod_counts(pod_rows)
    notes = tuple(note for note in (nodes.note, warnings.note) if note is not None)
    return ClusterOverview(
        context=context,
        namespace=namespace,
        all_namespaces=all_namespaces,
        nodes_total=nodes.total,
        nodes_ready=nodes.ready,
        nodes_not_ready=nodes.not_ready,
        cpu_use_m=nodes.cpu_use_m,
        cpu_cap_m=nodes.cpu_cap_m,
        mem_use_b=nodes.mem_use_b,
        mem_cap_b=nodes.mem_cap_b,
        pods_total=pods.total,
        pods_running=pods.running,
        pods_pending=pods.pending,
        pods_failed=pods.failed,
        pods_succeeded=pods.succeeded,
        pods_other=pods.other,
        warnings_total=warnings.total,
        recent_warnings=warnings.recent,
        notes=notes,
    )
