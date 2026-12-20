"""Tests for the Wave 3B observability core: events versions, favorites, overview."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from tests.fakes import FakeKubeClient, raw_event, raw_namespace, raw_pod

from kuno.k8s.client import KubeApiError
from kuno.k8s.overview import MAX_RECENT_WARNINGS, _pod_counts, fetch_overview
from kuno.k8s.resources import (
    events_path,
    get_resource_events_with_version,
    list_events_with_version,
    list_resources,
    parse_event_summary,
    render_row_details,
)
from kuno.models import ContextRow, ExplorerView, NamespaceRow, PodRow

if TYPE_CHECKING:
    from kuno.k8s.resources import ListResult, ResourceRow

_PODS = "/api/v1/namespaces/payments/pods"
_PODS_ALL = "/api/v1/pods"
_POD_METRICS = "/apis/metrics.k8s.io/v1beta1/namespaces/payments/pods"
_POD_METRICS_ALL = "/apis/metrics.k8s.io/v1beta1/pods"
_NODES = "/api/v1/nodes"
_NODE_METRICS = "/apis/metrics.k8s.io/v1beta1/nodes"
_EVENTS = "/api/v1/namespaces/payments/events"
_EVENTS_ALL = "/api/v1/events"
_NAMESPACES = "/api/v1/namespaces"
_NOW = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
_GIB = 1024**3


def _iso(seconds_ago: int) -> str:
    return (_NOW - timedelta(seconds=seconds_ago)).isoformat()


def _raw_node(name: str = "node-a", *, ready: bool = True) -> dict[str, object]:
    """Build a raw Node JSON object."""
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": name, "creationTimestamp": "2025-12-31T00:00:00Z"},
        "spec": {},
        "status": {
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
            "allocatable": {"cpu": "4", "memory": "8192Mi"},
        },
    }


def _node_usage(name: str, cpu: str, memory: str) -> dict[str, object]:
    return {"metadata": {"name": name}, "usage": {"cpu": cpu, "memory": memory}}


# --- events ------------------------------------------------------------------------


def test_parse_event_summary_reads_the_raw_object() -> None:
    event = parse_event_summary(raw_event(name="evt-9", event_type="Warning"), _NOW)

    assert event is not None
    assert (event.name, event.event_type, event.reason, event.object_kind) == (
        "evt-9",
        "Warning",
        "Scheduled",
        "Pod",
    )
    assert event.age_seconds == 0


def test_parse_event_summary_defaults_now_when_omitted() -> None:
    event = parse_event_summary(raw_event(name="evt-now"))

    assert event is not None
    assert event.name == "evt-now"


def test_parse_event_summary_without_a_name_is_none() -> None:
    assert parse_event_summary({"type": "Normal"}, _NOW) is None


def test_parse_event_summary_falls_back_through_the_timestamps() -> None:
    raw = raw_event(name="evt-fallback")
    raw["eventTime"] = None
    raw["lastTimestamp"] = None
    raw["metadata"] = {"name": "evt-fallback", "creationTimestamp": _iso(120)}

    event = parse_event_summary(raw, _NOW)

    assert event is not None
    assert event.age_seconds == 120


def test_parse_event_summary_prefers_event_time() -> None:
    raw = raw_event(name="evt-ordered", ts=_iso(600))
    raw["eventTime"] = _iso(60)

    event = parse_event_summary(raw, _NOW)

    assert event is not None
    assert event.age_seconds == 60


@pytest.mark.parametrize(("namespace", "expected"), [(None, _EVENTS_ALL), ("", _EVENTS_ALL)])
def test_events_path_cluster_wide(namespace: str | None, expected: str) -> None:
    assert events_path(namespace) == expected


def test_events_path_namespaced() -> None:
    assert events_path("payments") == _EVENTS


def test_events_path_treats_blank_namespace_as_cluster_wide() -> None:
    assert events_path("   ") == _EVENTS_ALL


async def test_list_events_with_version_sorts_oldest_first() -> None:
    client = FakeKubeClient()
    client.json_routes[_EVENTS] = {
        "metadata": {"resourceVersion": "77"},
        "items": [
            raw_event(name="old", ts=_iso(300)),
            raw_event(name="new", ts=_iso(10)),
            raw_event(name="mid", ts=_iso(100)),
        ],
    }

    events, version = await list_events_with_version(client, "payments")

    assert [event.name for event in events] == ["old", "mid", "new"]
    assert version == "77"
    assert client.calls == [("GET_JSON", _EVENTS, None)]


async def test_list_events_with_version_passes_the_field_selector() -> None:
    client = FakeKubeClient()
    client.json_routes[_EVENTS] = {"metadata": {"resourceVersion": "5"}, "items": []}

    _, version = await list_events_with_version(
        client, "payments", field_selector="involvedObject.name=api-0"
    )

    assert version == "5"
    assert client.calls == [("GET_JSON", _EVENTS, {"fieldSelector": "involvedObject.name=api-0"})]


async def test_list_events_with_version_fetches_the_cluster_scope() -> None:
    client = FakeKubeClient()
    client.json_routes[_EVENTS_ALL] = {"metadata": {"resourceVersion": "9"}, "items": []}

    events, version = await list_events_with_version(client, None)

    assert events == []
    assert version == "9"
    assert client.calls == [("GET_JSON", _EVENTS_ALL, None)]


async def test_get_resource_events_with_version_selects_on_kind() -> None:
    client = FakeKubeClient()
    client.json_routes[_EVENTS] = {"metadata": {"resourceVersion": "11"}, "items": []}

    events, version = await get_resource_events_with_version(
        client, ExplorerView.PODS, "payments", "api-0"
    )

    assert events == []
    assert version == "11"
    assert client.calls == [
        (
            "GET_JSON",
            _EVENTS,
            {"fieldSelector": "involvedObject.name=api-0,involvedObject.kind=Pod"},
        )
    ]


# --- favorites ---------------------------------------------------------------------


def _contexts(result: ListResult[ResourceRow]) -> list[ContextRow]:
    return [row for row in result.items if isinstance(row, ContextRow)]


def _namespaces(result: ListResult[ResourceRow]) -> list[NamespaceRow]:
    return [row for row in result.items if isinstance(row, NamespaceRow)]


async def test_list_resources_contexts_sort_favorites_first() -> None:
    client = FakeKubeClient()

    result = await list_resources(
        client, ExplorerView.CONTEXTS, "payments", favorite_contexts=(" staging ", "missing")
    )

    assert [(row.name, row.favorite) for row in _contexts(result)] == [
        ("staging", True),
        ("prod", False),
    ]
    assert client.calls == []


async def test_list_resources_contexts_without_favorites_keep_the_kubeconfig_order() -> None:
    client = FakeKubeClient()

    result = await list_resources(client, ExplorerView.CONTEXTS, "payments")

    assert [row.name for row in _contexts(result)] == ["prod", "staging"]
    assert not any(row.favorite for row in _contexts(result))


async def test_list_resources_namespaces_sort_favorites_first_and_keep_hidden_filtering() -> None:
    client = FakeKubeClient()
    client.json_routes[_NAMESPACES] = {
        "metadata": {"resourceVersion": "3"},
        "items": [
            raw_namespace("kube-system"),
            raw_namespace("payments"),
            raw_namespace("default"),
            raw_namespace("argocd"),
        ],
    }

    result = await list_resources(
        client,
        ExplorerView.NAMESPACES,
        None,
        hidden_patterns=("kube-*",),
        favorite_namespaces=("default",),
    )

    assert [(row.name, row.favorite) for row in _namespaces(result)] == [
        ("default", True),
        ("argocd", False),
        ("payments", False),
    ]
    assert result.resource_version == "3"


async def test_list_resources_namespaces_without_favorites_keep_the_api_order() -> None:
    client = FakeKubeClient()
    client.json_routes[_NAMESPACES] = {
        "items": [raw_namespace("payments"), raw_namespace("default")],
    }

    result = await list_resources(client, ExplorerView.NAMESPACES, None)

    assert [row.name for row in _namespaces(result)] == ["payments", "default"]
    assert not any(row.favorite for row in _namespaces(result))


async def test_list_resources_namespaces_show_hidden_still_favor_first() -> None:
    client = FakeKubeClient()
    client.json_routes[_NAMESPACES] = {
        "items": [raw_namespace("kube-system"), raw_namespace("payments")],
    }

    result = await list_resources(
        client,
        ExplorerView.NAMESPACES,
        None,
        hidden_patterns=("kube-*",),
        show_hidden=True,
        favorite_namespaces=("kube-system",),
    )

    assert [(row.name, row.favorite) for row in _namespaces(result)] == [
        ("kube-system", True),
        ("payments", False),
    ]


def test_use_limit_appends_the_limit_percentage() -> None:
    row = PodRow(
        name="api-0",
        ready_count=1,
        total_count=1,
        status="Running",
        restarts=0,
        age_seconds=60,
        containers=("app",),
        cpu_use_m=250,
        cpu_req_m=100,
        cpu_lim_m=500,
    )

    assert "250m/100m  lim 500m (50%)" in render_row_details(row)


# --- overview ----------------------------------------------------------------------


def _pods_payload() -> dict[str, object]:
    return {
        "metadata": {"resourceVersion": "100"},
        "items": [
            raw_pod("run-1"),
            raw_pod("run-2"),
            raw_pod("run-3"),
            raw_pod("pend-1", phase="Pending", containers=()),
            raw_pod("crash-1", ready=False, waiting_reason="CrashLoopBackOff"),
            raw_pod("fail-1", phase="Failed", containers=()),
            raw_pod("done-1", phase="Succeeded", containers=()),
            raw_pod("odd-1", deletion_timestamp="2026-01-01T00:00:00Z"),
        ],
    }


def _warnings(count: int, now: datetime) -> list[dict[str, object]]:
    """``count`` warning events, newest first (``warn-0`` is the newest)."""
    return [
        raw_event(
            name=f"warn-{index}",
            event_type="Warning",
            ts=(now - timedelta(minutes=index)).isoformat(),
        )
        for index in range(count)
    ]


async def test_fetch_overview_aggregates_nodes_pods_and_warnings() -> None:
    client = FakeKubeClient()
    now = datetime.now(UTC)
    client.json_routes[_PODS] = _pods_payload()
    client.json_routes[_POD_METRICS] = {"items": []}
    client.json_routes[_NODES] = {
        "items": [_raw_node("node-a"), _raw_node("node-b", ready=False)],
    }
    client.json_routes[_NODE_METRICS] = {
        "items": [
            _node_usage("node-a", "1500m", "1Gi"),
            _node_usage("node-b", "500m", "512Mi"),
        ],
    }
    client.json_routes[_EVENTS] = {
        "metadata": {"resourceVersion": "55"},
        "items": [
            *_warnings(14, now),
            raw_event(name="normal-1", ts=(now - timedelta(minutes=30)).isoformat()),
        ],
    }

    overview = await fetch_overview(client, context="prod", namespace="payments")

    assert (overview.context, overview.namespace, overview.all_namespaces) == (
        "prod",
        "payments",
        False,
    )
    assert (overview.nodes_total, overview.nodes_ready, overview.nodes_not_ready) == (2, 1, 1)
    assert overview.cpu_use_m == 2000
    assert overview.cpu_cap_m == 8000
    assert overview.mem_use_b == _GIB + 512 * 1024**2
    assert overview.mem_cap_b == 2 * 8192 * 1024**2
    assert overview.pods_total == 8
    assert overview.pods_running == 3
    assert overview.pods_pending == 1
    assert overview.pods_failed == 2
    assert overview.pods_succeeded == 1
    assert overview.pods_other == 1
    assert overview.warnings_total == 14
    assert len(overview.recent_warnings) == MAX_RECENT_WARNINGS
    assert [event.name for event in overview.recent_warnings] == [
        f"warn-{index}" for index in range(MAX_RECENT_WARNINGS)
    ]
    assert overview.notes == ()


async def test_fetch_overview_all_namespaces_uses_cluster_scope() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS_ALL] = _pods_payload()
    client.json_routes[_POD_METRICS_ALL] = {"items": []}
    client.json_routes[_NODES] = {"items": [_raw_node("node-a")]}
    client.json_routes[_NODE_METRICS] = {"items": [_node_usage("node-a", "500m", "1Gi")]}
    client.json_routes[_EVENTS_ALL] = {"items": []}

    overview = await fetch_overview(
        client, context="prod", namespace="payments", all_namespaces=True
    )

    assert overview.all_namespaces is True
    assert overview.namespace == "payments"
    assert overview.warnings_total == 0
    assert overview.recent_warnings == ()
    assert {path for _, path, _ in client.calls} == {
        _PODS_ALL,
        _POD_METRICS_ALL,
        _NODES,
        _NODE_METRICS,
        _EVENTS_ALL,
    }


async def test_fetch_overview_degrades_when_nodes_are_forbidden() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = _pods_payload()
    client.json_routes[_NODES] = KubeApiError("forbidden", status=403, reason="Forbidden")
    client.json_routes[_EVENTS] = {"items": []}

    overview = await fetch_overview(client, context="prod", namespace="payments")

    assert overview.nodes_total is None
    assert (overview.nodes_ready, overview.nodes_not_ready) == (0, 0)
    assert overview.cpu_cap_m is None
    assert overview.mem_cap_b is None
    assert overview.notes == ("Nodes: permission denied (403)",)
    assert overview.pods_total == 8


async def test_fetch_overview_degrades_when_events_are_forbidden() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = _pods_payload()
    client.json_routes[_POD_METRICS] = {"items": []}
    client.json_routes[_NODES] = {"items": [_raw_node("node-a")]}
    client.json_routes[_NODE_METRICS] = {"items": [_node_usage("node-a", "500m", "1Gi")]}
    client.json_routes[_EVENTS] = KubeApiError("forbidden", status=403, reason="Forbidden")

    overview = await fetch_overview(client, context="prod", namespace="payments")

    assert overview.warnings_total == 0
    assert overview.recent_warnings == ()
    assert overview.notes == ("Events: unavailable (403)",)


async def test_fetch_overview_notes_missing_node_metrics() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = {"items": []}
    client.json_routes[_NODES] = {"items": [_raw_node("node-a")]}
    client.json_routes[_EVENTS] = {"items": []}

    overview = await fetch_overview(client, context="prod", namespace="payments")

    assert overview.nodes_total == 1
    assert overview.cpu_use_m is None
    assert overview.mem_use_b is None
    assert overview.cpu_cap_m == 4000
    assert overview.notes == ("Node metrics unavailable",)


async def test_fetch_overview_reraises_a_pod_listing_failure() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = KubeApiError("boom", status=500)
    client.json_routes[_NODES] = {"items": [_raw_node("node-a")]}
    client.json_routes[_EVENTS] = {"items": []}

    with pytest.raises(KubeApiError, match="boom"):
        await fetch_overview(client, context="prod", namespace="payments")


async def test_fetch_overview_reraises_an_unexpected_node_failure() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = {"items": []}
    client.json_routes[_NODES] = RuntimeError("kaboom")
    client.json_routes[_EVENTS] = {"items": []}

    with pytest.raises(RuntimeError, match="kaboom"):
        await fetch_overview(client, context="prod", namespace="payments")


def test_pod_counts_distinguishes_healthy_and_failed_init_states() -> None:
    def _row(name: str, status: str) -> PodRow:
        return PodRow(
            name=name,
            ready_count=0,
            total_count=1,
            status=status,
            restarts=0,
            age_seconds=10,
            containers=("app",),
        )

    counts = _pod_counts(
        [
            _row("init-run", "Init:Running"),
            _row("init-pod", "Init:PodInitializing"),
            _row("init-create", "Init:ContainerCreating"),
            _row("init-err", "Init:Error"),
            _row("init-err-code", "Init:Error:1"),
            _row("init-crash", "Init:CrashLoopBackOff"),
            _row("init-oom", "Init:OOMKilled"),
            _row("init-pull", "Init:ImagePullBackOff"),
        ]
    )

    assert counts.total == 8
    assert counts.pending == 3
    assert counts.failed == 5
    assert counts.running == 0
    assert counts.succeeded == 0
    assert counts.other == 0


async def test_fetch_overview_degrades_when_nodes_return_404() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = {"items": []}
    client.json_routes[_NODES] = KubeApiError("not found", status=404, reason="NotFound")
    client.json_routes[_EVENTS] = {"items": []}

    overview = await fetch_overview(client, context="prod", namespace="payments")

    assert overview.nodes_total is None
    assert overview.notes == ("Nodes: unavailable (404)",)


async def test_fetch_overview_reraises_an_unexpected_events_failure() -> None:
    client = FakeKubeClient()
    client.json_routes[_PODS] = {"items": []}
    client.json_routes[_NODES] = {"items": [_raw_node("node-a")]}
    client.json_routes[_EVENTS] = RuntimeError("events boom")

    with pytest.raises(RuntimeError, match="events boom"):
        await fetch_overview(client, context="prod", namespace="payments")
