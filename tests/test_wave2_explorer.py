"""Integration tests for Wave 2 explorer views, actions and relational drill-downs."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, cast

import pytest
from tests.fakes import (
    FakeKubeClient,
    raw_deployment,
    raw_namespace,
    raw_pod,
    raw_service,
    raw_statefulset,
)
from textual.coordinate import Coordinate
from textual.widgets import Static

from kuno.app import KunoApp
from kuno.config import KunoConfig
from kuno.ext import ENTRY_POINT_GROUP, load_extras
from kuno.models import (
    ExplorerView,
    StartupConfig,
    WorkloadSource,
)
from kuno.ui.explorer import ExplorerScreen, ExplorerTable
from kuno.ui.logs_screen import LogsScreen
from kuno.ui.modals import _VIEW_KEYS, ConfirmActionScreen, ShortcutScreen
from kuno.ui.registry import row_namespace, view_spec

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Mapping
    from pathlib import Path
    from typing import TypeAlias

    from textual.pilot import Pilot

_JsonRoute: TypeAlias = (
    "dict[str, object] | Exception | Callable[[Mapping[str, str] | None], dict[str, object]]"
)

_CREATED = "2026-01-01T00:00:00Z"
_PODS = "/api/v1/namespaces/payments/pods"
_ALL_PODS = "/api/v1/pods"
_NAMESPACES = "/api/v1/namespaces"
_DEPLOYMENTS = "/apis/apps/v1/namespaces/payments/deployments"
_STATEFULSETS = "/apis/apps/v1/namespaces/payments/statefulsets"
_DAEMONSETS = "/apis/apps/v1/namespaces/payments/daemonsets"
_REPLICASETS = "/apis/apps/v1/namespaces/payments/replicasets"
_JOBS = "/apis/batch/v1/namespaces/payments/jobs"
_CRONJOBS = "/apis/batch/v1/namespaces/payments/cronjobs"
_SERVICES = "/api/v1/namespaces/payments/services"
_NODES = "/api/v1/nodes"
_NODE_METRICS = "/apis/metrics.k8s.io/v1beta1/nodes"
_POD_METRICS = "/apis/metrics.k8s.io/v1beta1/namespaces/payments/pods"
_INGRESSES = "/apis/networking.k8s.io/v1/namespaces/payments/ingresses"
_HPA = "/apis/autoscaling/v2/namespaces/payments/horizontalpodautoscalers"
_PV = "/api/v1/persistentvolumes"
_STORAGECLASSES = "/apis/storage.k8s.io/v1/storageclasses"
_ENDPOINTS = "/apis/discovery.k8s.io/v1/namespaces/payments/endpointslices"
_PDB = "/apis/policy/v1/namespaces/payments/poddisruptionbudgets"
_NETPOL = "/apis/networking.k8s.io/v1/namespaces/payments/networkpolicies"
_SERVICEACCOUNTS = "/api/v1/namespaces/payments/serviceaccounts"
_ROLES = "/apis/rbac.authorization.k8s.io/v1/namespaces/payments/roles"
_CLUSTERROLES = "/apis/rbac.authorization.k8s.io/v1/clusterroles"
_ROLEBINDINGS = "/apis/rbac.authorization.k8s.io/v1/namespaces/payments/rolebindings"
_CLUSTERROLEBINDINGS = "/apis/rbac.authorization.k8s.io/v1/clusterrolebindings"
_STRATEGIC_MERGE = "application/strategic-merge-patch+json"


def _cell_text(value: object) -> str:
    plain = getattr(value, "plain", None)
    return plain if isinstance(plain, str) else str(value)


def _meta(
    name: str,
    *,
    namespace: str | None = "payments",
    labels: Mapping[str, str] | None = None,
    annotations: Mapping[str, str] | None = None,
    uid: str | None = None,
    owners: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    metadata: dict[str, object] = {"name": name, "creationTimestamp": _CREATED}
    if namespace is not None:
        metadata["namespace"] = namespace
    if labels is not None:
        metadata["labels"] = dict(labels)
    if annotations is not None:
        metadata["annotations"] = dict(annotations)
    if uid is not None:
        metadata["uid"] = uid
    if owners is not None:
        metadata["ownerReferences"] = owners
    return metadata


def _pod(
    name: str,
    *,
    namespace: str = "payments",
    labels: Mapping[str, str] | None = None,
    node: str = "node-1",
    owners: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    pod = raw_pod(name)
    metadata = cast("dict[str, object]", pod["metadata"])
    metadata["namespace"] = namespace
    if labels is not None:
        metadata["labels"] = dict(labels)
    if owners is not None:
        metadata["ownerReferences"] = owners
    spec = cast("dict[str, object]", pod["spec"])
    spec["nodeName"] = node
    return pod


def _job(
    name: str = "migrate",
    *,
    namespace: str = "payments",
    selector: Mapping[str, str] | None = None,
    owners: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    spec: dict[str, object] = {
        "completions": 1,
        "template": {"spec": {"containers": [{"name": "job", "image": "busybox:1.36"}]}},
    }
    if selector is not None:
        spec["selector"] = {"matchLabels": dict(selector)}
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": _meta(name, namespace=namespace, owners=owners),
        "spec": spec,
        "status": {
            "succeeded": 1,
            "startTime": _CREATED,
            "completionTime": "2026-01-01T00:05:00Z",
        },
    }


def _cronjob(
    name: str = "nightly",
    *,
    namespace: str = "payments",
    suspended: bool = False,
    has_template: bool = True,
) -> dict[str, object]:
    spec: dict[str, object] = {"schedule": "0 2 * * *", "suspend": suspended}
    if has_template:
        spec["jobTemplate"] = {
            "metadata": {"labels": {"cron": name}},
            "spec": {"template": {"spec": {"containers": [{"name": "job", "image": "busybox"}]}}},
        }
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": _meta(name, namespace=namespace, uid=f"uid-{name}"),
        "spec": spec,
        "status": {"lastScheduleTime": _CREATED, "active": []},
    }


def _daemonset(
    name: str = "fluentd",
    *,
    selector: Mapping[str, str] | None = None,
) -> dict[str, object]:
    labels = {"app": "fluentd"} if selector is None else dict(selector)
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": _meta(name),
        "spec": {
            "selector": {"matchLabels": labels},
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "fluentd",
                            "image": "fluentd:v1",
                            "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}},
                        }
                    ]
                }
            },
        },
        "status": {
            "desiredNumberScheduled": 3,
            "currentNumberScheduled": 3,
            "numberReady": 3,
            "updatedNumberScheduled": 3,
            "numberAvailable": 3,
        },
    }


def _replicaset(
    name: str = "rs-one",
    *,
    selector: Mapping[str, str] | None = None,
    owner: tuple[str, str] | None = ("Deployment", "api"),
) -> dict[str, object]:
    labels = {"tier": "rs"} if selector is None else dict(selector)
    owners: list[dict[str, object]] | None = None
    if owner is not None:
        owners = [{"kind": owner[0], "name": owner[1], "controller": True}]
    return {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": _meta(name, owners=owners),
        "spec": {
            "replicas": 2,
            "selector": {"matchLabels": labels},
            "template": {"spec": {"containers": [{"name": "app", "image": "api:1"}]}},
        },
        "status": {"replicas": 2, "readyReplicas": 2},
    }


def _node(
    name: str = "node-1",
    *,
    ready: bool = True,
    unschedulable: bool = False,
) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": _meta(
            name,
            namespace=None,
            labels={"node-role.kubernetes.io/control-plane": ""},
        ),
        "spec": {
            "unschedulable": unschedulable,
            "taints": [{"key": "dedicated", "value": "gpu", "effect": "NoSchedule"}],
        },
        "status": {
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
            "capacity": {"cpu": "8", "memory": "16Gi"},
            "allocatable": {"cpu": "4", "memory": "8Gi"},
            "addresses": [{"type": "InternalIP", "address": "10.0.0.1"}],
            "nodeInfo": {
                "kubeletVersion": "v1.30.1",
                "osImage": "Ubuntu 24.04",
                "containerRuntimeVersion": "containerd://1.7.20",
            },
        },
    }


def _ingress(
    name: str = "web",
    *,
    backend: str | None = "api-svc",
) -> dict[str, object]:
    spec: dict[str, object] = {"ingressClassName": "nginx"}
    if backend is not None:
        spec["rules"] = [
            {
                "host": "api.example.com",
                "http": {
                    "paths": [
                        {
                            "path": "/",
                            "pathType": "Prefix",
                            "backend": {"service": {"name": backend, "port": {"number": 80}}},
                        }
                    ]
                },
            }
        ]
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "Ingress",
        "metadata": _meta(name),
        "spec": spec,
        "status": {"loadBalancer": {"ingress": [{"ip": "203.0.113.10"}]}},
    }


def _hpa(name: str = "api-hpa") -> dict[str, object]:
    return {
        "apiVersion": "autoscaling/v2",
        "kind": "HorizontalPodAutoscaler",
        "metadata": _meta(name),
        "spec": {
            "scaleTargetRef": {"kind": "Deployment", "name": "api"},
            "minReplicas": 2,
            "maxReplicas": 10,
            "metrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "cpu",
                        "target": {"type": "Utilization", "averageUtilization": 70},
                    },
                }
            ],
        },
        "status": {
            "currentReplicas": 2,
            "desiredReplicas": 3,
            "currentMetrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "cpu",
                        "current": {"averageUtilization": 40},
                    },
                }
            ],
        },
    }


def _pv(name: str = "pv-1") -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": _meta(name, namespace=None),
        "spec": {
            "capacity": {"storage": "10Gi"},
            "accessModes": ["ReadWriteOnce"],
            "persistentVolumeReclaimPolicy": "Delete",
            "storageClassName": "standard",
            "claimRef": {"namespace": "payments", "name": "data-0"},
        },
        "status": {"phase": "Bound"},
    }


def _storageclass(name: str = "standard") -> dict[str, object]:
    return {
        "apiVersion": "storage.k8s.io/v1",
        "kind": "StorageClass",
        "metadata": _meta(
            name,
            namespace=None,
            annotations={"storageclass.kubernetes.io/is-default-class": "true"},
        ),
        "provisioner": "rancher.io/local-path",
        "reclaimPolicy": "Delete",
        "volumeBindingMode": "WaitForFirstConsumer",
        "allowVolumeExpansion": True,
    }


def _endpointslice(name: str = "api-svc-abc") -> dict[str, object]:
    return {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "metadata": _meta(
            name,
            labels={"kubernetes.io/service-name": "api-svc"},
        ),
        "addressType": "IPv4",
        "ports": [{"port": 80, "protocol": "TCP"}],
        "endpoints": [
            {"addresses": ["10.0.0.2"], "conditions": {"ready": True}},
        ],
    }


def _pdb(name: str = "api-pdb") -> dict[str, object]:
    return {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": _meta(name),
        "spec": {"minAvailable": 1, "selector": {"matchLabels": {"app": "api"}}},
        "status": {"disruptionsAllowed": 1, "currentHealthy": 2, "desiredHealthy": 2},
    }


def _netpol(name: str = "api-netpol") -> dict[str, object]:
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": _meta(name),
        "spec": {
            "podSelector": {"matchLabels": {"app": "api"}},
            "policyTypes": ["Ingress"],
            "ingress": [{"ports": [{"port": 80, "protocol": "TCP"}]}],
        },
    }


def _serviceaccount(name: str = "default") -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": _meta(name),
        "secrets": [{"name": "default-token"}],
    }


def _role(name: str = "pod-reader") -> dict[str, object]:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "Role",
        "metadata": _meta(name),
        "rules": [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]}],
    }


def _clusterrole(name: str = "cluster-reader") -> dict[str, object]:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRole",
        "metadata": _meta(name, namespace=None),
        "aggregationRule": {"clusterRoleSelectors": [{"matchLabels": {"rbac": "agg"}}]},
        "rules": [{"apiGroups": [""], "resources": ["nodes"], "verbs": ["get"]}],
    }


def _rolebinding(name: str = "read-pods") -> dict[str, object]:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "RoleBinding",
        "metadata": _meta(name),
        "roleRef": {"kind": "Role", "name": "pod-reader", "apiGroup": "rbac.authorization.k8s.io"},
        "subjects": [{"kind": "User", "name": "alice"}],
    }


def _clusterrolebinding(name: str = "read-nodes") -> dict[str, object]:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRoleBinding",
        "metadata": _meta(name, namespace=None),
        "roleRef": {
            "kind": "ClusterRole",
            "name": "cluster-reader",
            "apiGroup": "rbac.authorization.k8s.io",
        },
        "subjects": [{"kind": "User", "name": "admin"}],
    }


def _list(*items: dict[str, object]) -> dict[str, object]:
    return {"items": list(items)}


def _base_routes() -> dict[str, _JsonRoute]:
    return {
        _PODS: _list(_pod("api-0", labels={"app": "api"})),
        _POD_METRICS: _list(),
        _NAMESPACES: _list(raw_namespace("payments"), raw_namespace("alpha")),
    }


def _patch_client(
    monkeypatch: pytest.MonkeyPatch,
    routes: dict[str, _JsonRoute],
    clients: list[FakeKubeClient] | None = None,
) -> None:
    def _build_client(
        context: str, config_file: str | None = None, *, reusable: bool = False
    ) -> FakeKubeClient:
        client = FakeKubeClient(
            context=context, config_file=config_file, reusable=reusable, json_routes=routes
        )
        if clients is not None:
            clients.append(client)
        return client

    monkeypatch.setattr("kuno.app.KubeClient", _build_client)


class _Mounted:
    def __init__(
        self,
        app: KunoApp,
        pilot: Pilot[None],
        clients: list[FakeKubeClient],
        notifications: list[tuple[str, str]],
    ) -> None:
        self.app = app
        self.pilot = pilot
        self._clients = clients
        self.notifications = notifications

    @property
    def client(self) -> FakeKubeClient:
        assert self._clients
        return self._clients[0]

    @property
    def explorer(self) -> ExplorerScreen:
        screen = self.app.screen
        assert isinstance(screen, ExplorerScreen)
        return screen

    @property
    def table(self) -> ExplorerTable:
        return self.explorer.query_one("#pod-table", ExplorerTable)

    def names(self) -> list[str]:
        return [
            _cell_text(self.table.get_cell_at(Coordinate(row, 0)))
            for row in range(self.table.row_count)
        ]

    def select_name(self, name: str) -> None:
        for index, row in enumerate(self.explorer._ordered_rows()):
            if row.name == name:
                self.table.move_cursor(row=index, animate=False)
                return
        raise AssertionError(f"row {name!r} not visible in {self.names()}")


async def _settle(turns: int = 6) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


@asynccontextmanager
async def _mount(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    routes: dict[str, _JsonRoute],
    *,
    read_only: bool = False,
    all_namespaces: bool = False,
    size: tuple[int, int] = (118, 36),
) -> AsyncGenerator[_Mounted]:
    clients: list[FakeKubeClient] = []
    _patch_client(monkeypatch, routes, clients)
    app = KunoApp(
        StartupConfig(
            context="prod",
            namespace="payments",
            all_namespaces=all_namespaces,
            read_only=read_only,
        ),
        KunoConfig(path=tmp_path / "config.toml"),
        show_splash=False,
    )
    notifications: list[tuple[str, str]] = []

    def record(
        message: object,
        *,
        severity: str = "information",
        title: str = "",
        timeout: float | None = None,
        markup: bool = True,
    ) -> None:
        notifications.append((str(message), severity))

    monkeypatch.setattr(app, "notify", record)
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        yield _Mounted(app, pilot, clients, notifications)


# --- test 1: shortcuts ------------------------------------------------------------


async def test_view_keys_cover_every_explorer_view_and_shortcuts_render(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert set(_VIEW_KEYS) == set(ExplorerView)
    routes = _base_routes()
    routes[_CRONJOBS] = _list(_cronjob())
    routes[_NODES] = _list(_node())
    routes[_INGRESSES] = _list(_ingress())
    routes[_CLUSTERROLES] = _list(_clusterrole())
    _patch_client(monkeypatch, routes)
    app = KunoApp(
        StartupConfig(context="prod", namespace="payments"),
        KunoConfig(path=tmp_path / "config.toml"),
        show_splash=False,
    )
    async with app.run_test() as pilot:
        await _settle()
        explorer = app.screen
        assert isinstance(explorer, ExplorerScreen)
        for command, view in (
            (":cronjobs", ExplorerView.CRONJOBS),
            (":nodes", ExplorerView.NODES),
            (":ingresses", ExplorerView.INGRESSES),
            (":clusterroles", ExplorerView.CLUSTERROLES),
        ):
            explorer.execute_command(command)
            await _settle()
            await pilot.pause()
            assert explorer.current_view is view
            await pilot.press("question_mark")
            await _settle()
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, ShortcutScreen)
            assert screen._view is view
            await pilot.press("escape")
            await _settle()
            await pilot.pause()
            assert isinstance(app.screen, ExplorerScreen)


# --- test 2: all 17 views render at 118x36 ----------------------------------------


_VIEW_ROWS: tuple[tuple[ExplorerView, str, str], ...] = (
    (ExplorerView.JOBS, "migrate", "migrate"),
    (ExplorerView.CRONJOBS, "nightly", "nightly"),
    (ExplorerView.DAEMONSETS, "fluentd", "fluentd"),
    (ExplorerView.REPLICASETS, "rs-one", "rs-one"),
    (ExplorerView.NODES, "node-1", "node-1"),
    (ExplorerView.INGRESSES, "web", "web"),
    (ExplorerView.HPA, "api-hpa", "api-hpa"),
    (ExplorerView.PV, "pv-1", "pv-1"),
    (ExplorerView.STORAGECLASSES, "standard", "standard (default)"),
    (ExplorerView.ENDPOINTS, "api-svc-abc", "api-svc-abc"),
    (ExplorerView.PDB, "api-pdb", "api-pdb"),
    (ExplorerView.NETPOL, "api-netpol", "api-netpol"),
    (ExplorerView.SERVICEACCOUNTS, "default", "default"),
    (ExplorerView.ROLES, "pod-reader", "pod-reader"),
    (ExplorerView.CLUSTERROLES, "cluster-reader", "cluster-reader"),
    (ExplorerView.ROLEBINDINGS, "read-pods", "read-pods"),
    (ExplorerView.CLUSTERROLEBINDINGS, "read-nodes", "read-nodes"),
)


def _all_view_routes(*, with_node_metrics: bool) -> dict[str, _JsonRoute]:
    routes = _base_routes()
    routes[_JOBS] = _list(_job())
    routes[_CRONJOBS] = _list(_cronjob())
    routes[_DAEMONSETS] = _list(_daemonset())
    routes[_REPLICASETS] = _list(_replicaset())
    routes[_NODES] = _list(_node())
    if with_node_metrics:
        routes[_NODE_METRICS] = _list(
            {"metadata": {"name": "node-1"}, "usage": {"cpu": "500m", "memory": "2Gi"}}
        )
    routes[_INGRESSES] = _list(_ingress())
    routes[_HPA] = _list(_hpa())
    routes[_PV] = _list(_pv())
    routes[_STORAGECLASSES] = _list(_storageclass())
    routes[_ENDPOINTS] = _list(_endpointslice())
    routes[_PDB] = _list(_pdb())
    routes[_NETPOL] = _list(_netpol())
    routes[_SERVICEACCOUNTS] = _list(_serviceaccount())
    routes[_ROLES] = _list(_role())
    routes[_CLUSTERROLES] = _list(_clusterrole())
    routes[_ROLEBINDINGS] = _list(_rolebinding())
    routes[_CLUSTERROLEBINDINGS] = _list(_clusterrolebinding())
    return routes


async def test_all_new_views_list_and_render_at_118x36(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _all_view_routes(with_node_metrics=True)
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        await _settle()
        pilot = mounted.pilot
        explorer = mounted.explorer
        table = mounted.table
        for view, _name, expected_cell in _VIEW_ROWS:
            explorer.execute_command(f":{view.value}")
            await _settle()
            await pilot.pause()
            assert explorer.current_view is view
            assert table.row_count == 1, f"{view.value} listed {table.row_count} rows"
            assert _cell_text(table.get_cell_at(Coordinate(0, 0))) == expected_cell
            assert table.virtual_size.width <= table.size.width, (
                f"{view.value} overflows at 118 cols: "
                f"{table.virtual_size.width} > {table.size.width}"
            )
        explorer.execute_command(":nodes")
        await _settle()
        await pilot.pause()
        headers = [str(col.label) for col in table.ordered_columns]
        cpu_index = headers.index("CPU")
        mem_index = headers.index("Mem")
        assert _cell_text(table.get_cell_at(Coordinate(0, cpu_index))) == "500m/4 12%"
        assert _cell_text(table.get_cell_at(Coordinate(0, mem_index))) == "2Gi/8Gi 25%"


async def test_nodes_render_without_metrics_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _all_view_routes(with_node_metrics=False)
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        pilot = mounted.pilot
        await _settle()
        mounted.explorer.execute_command(":nodes")
        await _settle()
        await pilot.pause()
        table = mounted.table
        headers = [str(col.label) for col in table.ordered_columns]
        cpu_index = headers.index("CPU")
        assert _cell_text(table.get_cell_at(Coordinate(0, cpu_index))) == "-/4"
        metric_gets = [call for call in mounted.client.calls if call[1] == _NODE_METRICS]
        assert len(metric_gets) == 1
        await pilot.press("r")
        await _settle()
        await pilot.pause()
        metric_gets = [call for call in mounted.client.calls if call[1] == _NODE_METRICS]
        assert len(metric_gets) == 1


# --- test 3: CronJob trigger and suspend -----------------------------------------


async def test_cronjob_trigger_and_suspend_resume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cron = _cronjob()
    routes = _base_routes()
    routes[_CRONJOBS] = lambda _params: _list(cron)
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        pilot = mounted.pilot
        mounted.client.post_routes[_JOBS] = {"metadata": {"name": "nightly-manual-1"}}
        await _settle()
        mounted.explorer.execute_command(":cronjobs")
        await _settle()
        await pilot.pause()
        await pilot.press("t")
        await _settle()
        await pilot.pause()
        assert isinstance(mounted.app.screen, ConfirmActionScreen)
        assert mounted.app.screen._title == "Trigger cronjob/nightly"
        await pilot.press("y")
        await _settle()
        await pilot.pause()
        assert len(mounted.client.posts) == 1
        path, body, _content_type = mounted.client.posts[0]
        assert path == _JOBS
        metadata = cast("dict[str, object]", body["metadata"])
        annotations = cast("dict[str, object]", metadata["annotations"])
        assert annotations["cronjob.kubernetes.io/instantiate"] == "manual"
        owners = cast("list[dict[str, object]]", metadata["ownerReferences"])
        assert owners[0]["kind"] == "CronJob"
        assert owners[0]["name"] == "nightly"
        assert owners[0]["uid"] == "uid-nightly"
        assert mounted.notifications[-1] == ("Triggered job/nightly-manual-1", "information")

        await pilot.press("s")
        await _settle()
        await pilot.pause()
        assert isinstance(mounted.app.screen, ConfirmActionScreen)
        assert mounted.app.screen._title == "Suspend cronjob/nightly"
        await pilot.press("y")
        await _settle()
        await pilot.pause()
        assert len(mounted.client.patches) == 1
        patch_path, patch_body, _ptype = mounted.client.patches[0]
        assert patch_path == f"{_CRONJOBS}/nightly"
        assert patch_body == {"spec": {"suspend": True}}
        assert mounted.notifications[-1] == ("Suspended cronjob/nightly", "information")

        cast("dict[str, object]", cron["spec"])["suspend"] = True
        await pilot.press("r")
        await _settle()
        await pilot.pause()
        await pilot.press("s")
        await _settle()
        await pilot.pause()
        assert isinstance(mounted.app.screen, ConfirmActionScreen)
        assert mounted.app.screen._title == "Resume cronjob/nightly"
        await pilot.press("y")
        await _settle()
        await pilot.pause()
        assert len(mounted.client.patches) == 2
        assert mounted.client.patches[1][1] == {"spec": {"suspend": False}}
        assert mounted.notifications[-1] == ("Resumed cronjob/nightly", "information")


async def test_cronjob_actions_blocked_in_readonly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    routes[_CRONJOBS] = _list(_cronjob())
    async with _mount(monkeypatch, tmp_path, routes, read_only=True) as mounted:
        pilot = mounted.pilot
        await _settle()
        mounted.explorer.execute_command(":cronjobs")
        await _settle()
        await pilot.pause()
        await pilot.press("t")
        await _settle()
        await pilot.pause()
        assert isinstance(mounted.app.screen, ExplorerScreen)
        assert mounted.notifications[-1] == (
            "Read-only mode: trigger cronjob is disabled",
            "warning",
        )
        assert mounted.client.posts == []

        await pilot.press("s")
        await _settle()
        await pilot.pause()
        assert isinstance(mounted.app.screen, ExplorerScreen)
        assert mounted.notifications[-1] == (
            "Read-only mode: suspend cronjob is disabled",
            "warning",
        )
        assert mounted.client.patches == []


async def test_trigger_cronjob_missing_template_notifies_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    routes[_CRONJOBS] = _list(_cronjob("broken", has_template=False))
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        pilot = mounted.pilot
        await _settle()
        mounted.explorer.execute_command(":cronjobs")
        await _settle()
        await pilot.pause()
        await pilot.press("t")
        await _settle()
        await pilot.pause()
        await pilot.press("y")
        await _settle()
        await pilot.pause()
        assert mounted.client.posts == []
        assert mounted.notifications[-1][1] == "error"


# --- test 4: DaemonSet restart and workload logs ---------------------------------


async def test_daemonset_restart_and_daemonset_job_logs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    daemon_pod = _pod(
        "fluentd-abc",
        labels={"app": "fluentd"},
        owners=[{"kind": "DaemonSet", "name": "fluentd", "controller": True}],
    )
    job_pod = _pod(
        "migrate-xyz",
        labels={"job": "migrate"},
        owners=[{"kind": "Job", "name": "migrate", "controller": True}],
    )
    all_pods = [daemon_pod, job_pod]

    def pods_route(params: Mapping[str, str] | None) -> dict[str, object]:
        selector = "" if params is None else params.get("labelSelector", "")
        if selector in ("app=fluentd", "job=migrate", "job-name=migrate"):
            if selector == "app=fluentd":
                return _list(daemon_pod)
            return _list(job_pod)
        return _list(*all_pods)

    routes = _base_routes()
    routes[_PODS] = pods_route
    routes[_DAEMONSETS] = _list(_daemonset(selector={"app": "fluentd"}))
    routes[f"{_DAEMONSETS}/fluentd"] = _daemonset(selector={"app": "fluentd"})
    routes[_JOBS] = _list(_job("migrate"))
    routes[f"{_JOBS}/migrate"] = _job("migrate")
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        pilot = mounted.pilot
        await _settle()
        mounted.explorer.execute_command(":daemonsets")
        await _settle()
        await pilot.pause()
        await pilot.press("ctrl+r")
        await _settle()
        await pilot.pause()
        assert isinstance(mounted.app.screen, ConfirmActionScreen)
        assert mounted.app.screen._title == "Restart daemonset/fluentd"
        await pilot.press("y")
        await _settle()
        await pilot.pause()
        assert len(mounted.client.patches) == 1
        path, body, content_type = mounted.client.patches[0]
        assert path == f"{_DAEMONSETS}/fluentd"
        assert content_type == _STRATEGIC_MERGE
        annotations = cast(
            "dict[str, object]",
            cast("dict[str, object]", cast("dict[str, object]", body["spec"])["template"])[
                "metadata"
            ],
        )["annotations"]
        assert isinstance(annotations, dict)
        assert "kubectl.kubernetes.io/restartedAt" in annotations
        assert mounted.notifications[-1] == (
            "Restarted daemonset/fluentd",
            "information",
        )

        await pilot.press("l")
        await _settle()
        await pilot.pause()
        screen = mounted.app.screen
        assert isinstance(screen, LogsScreen)
        source = screen.logs_source
        assert isinstance(source, WorkloadSource)
        assert source.workload_kind == "daemonset"
        assert source.name == "fluentd"
        assert source.pod_names == ("fluentd-abc",)
        mounted.app.pop_screen()
        await _settle()

        mounted.explorer.execute_command(":jobs")
        await _settle()
        await pilot.pause()
        await pilot.press("l")
        await _settle()
        await pilot.pause()
        screen = mounted.app.screen
        assert isinstance(screen, LogsScreen)
        source = screen.logs_source
        assert isinstance(source, WorkloadSource)
        assert source.workload_kind == "job"
        assert source.name == "migrate"
        assert source.pod_names == ("migrate-xyz",)
        mounted.app.pop_screen()
        await _settle()

        mounted.explorer.execute_command(":pods")
        await _settle()
        await pilot.pause()
        mounted.select_name("fluentd-abc")
        await pilot.pause()
        await pilot.press("ctrl+l")
        await _settle()
        await pilot.pause()
        screen = mounted.app.screen
        assert isinstance(screen, LogsScreen)
        source = screen.logs_source
        assert isinstance(source, WorkloadSource)
        assert source.workload_kind == "daemonset"
        assert source.name == "fluentd"
        mounted.app.pop_screen()
        await _settle()

        mounted.explorer.execute_command(":pods")
        await _settle()
        await pilot.pause()
        mounted.select_name("migrate-xyz")
        await pilot.pause()
        await pilot.press("ctrl+l")
        await _settle()
        await pilot.pause()
        screen = mounted.app.screen
        assert isinstance(screen, LogsScreen)
        source = screen.logs_source
        assert isinstance(source, WorkloadSource)
        assert source.workload_kind == "job"
        assert source.name == "migrate"
        mounted.app.pop_screen()
        await _settle()
        selectors = [
            params.get("labelSelector")
            for _, path, params in mounted.client.calls
            if path == _PODS and params is not None
        ]
        assert "job-name=migrate" in selectors


# --- test 5: relational Enter drill-downs ----------------------------------------


def _drill_routes() -> dict[str, _JsonRoute]:
    routes = _base_routes()
    routes[_ALL_PODS] = _list(
        _pod("api-0", labels={"app": "api"}, node="node-1"),
        _pod("api-1", labels={"app": "api"}, node="node-2"),
        _pod("db-0", labels={"app": "db"}, node="node-1"),
        _pod("fluentd-0", labels={"app": "fluentd"}, node="node-1"),
        _pod("rs-0", labels={"tier": "rs"}, node="node-1"),
        _pod(
            "migrate-abc",
            labels={"job": "migrate"},
            node="node-1",
            owners=[{"kind": "Job", "name": "migrate", "controller": True}],
        ),
        _pod("alpha-0", namespace="alpha", labels={"app": "other"}, node="node-1"),
    )
    routes[_PODS] = _list(
        _pod("api-0", labels={"app": "api"}, node="node-1"),
        _pod("api-1", labels={"app": "api"}, node="node-2"),
        _pod("db-0", labels={"app": "db"}, node="node-1"),
        _pod("fluentd-0", labels={"app": "fluentd"}, node="node-1"),
        _pod("rs-0", labels={"tier": "rs"}, node="node-1"),
        _pod(
            "migrate-abc",
            labels={"job": "migrate"},
            node="node-1",
            owners=[{"kind": "Job", "name": "migrate", "controller": True}],
        ),
    )
    routes[_DEPLOYMENTS] = _list(raw_deployment("api", selector={"app": "api"}))
    routes[_STATEFULSETS] = _list(raw_statefulset("db", selector={"app": "db"}))
    routes[_DAEMONSETS] = _list(_daemonset(selector={"app": "fluentd"}))
    routes[_REPLICASETS] = _list(_replicaset(selector={"tier": "rs"}))
    cron_job = _job(
        "nightly-123",
        owners=[{"kind": "CronJob", "name": "nightly", "controller": True}],
    )
    routes[_JOBS] = _list(_job("migrate"), cron_job, _job("standalone"))
    routes[_CRONJOBS] = _list(_cronjob("nightly"))
    routes[_SERVICES] = _list(
        raw_service("api-svc", selector={"app": "api"}),
        raw_service("db-svc", selector={"app": "db"}),
    )
    routes[_NODES] = _list(_node("node-1"), _node("node-2"))
    routes[_INGRESSES] = _list(_ingress("web", backend="api-svc"))
    return routes


async def test_relational_drilldowns_for_workloads_and_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path, _drill_routes()) as mounted:
        pilot = mounted.pilot
        await _settle()
        cases = (
            (":deployments", ExplorerView.DEPLOYMENTS, "deployment/api", ["api-0", "api-1"]),
            (":statefulsets", ExplorerView.STATEFULSETS, "statefulset/db", ["db-0"]),
            (":daemonsets", ExplorerView.DAEMONSETS, "daemonset/fluentd", ["fluentd-0"]),
            (":replicasets", ExplorerView.REPLICASETS, "replicaset/rs-one", ["rs-0"]),
            (":jobs", ExplorerView.JOBS, "job/migrate", ["migrate-abc"]),
            (":services", ExplorerView.SERVICES, "service/api-svc", ["api-0", "api-1"]),
        )
        for command, view, label, expected_pods in cases:
            mounted.explorer.execute_command(command)
            await _settle()
            await pilot.pause()
            assert mounted.explorer.current_view is view
            if command == ":jobs":
                mounted.select_name("migrate")
                await pilot.pause()
            if command == ":services":
                mounted.select_name("api-svc")
                await pilot.pause()
            await pilot.press("enter")
            await _settle()
            await pilot.pause()
            assert mounted.explorer.current_view is ExplorerView.PODS
            assert mounted.explorer._scope is not None
            assert mounted.explorer._scope.label == label
            assert mounted.explorer.query_one("#pod-panel").border_title == f"Pods ({label})"
            assert sorted(mounted.names()) == sorted(expected_pods)
            await pilot.press("backspace")
            await _settle()
            await pilot.pause()
            assert mounted.explorer.current_view is view
            assert mounted.explorer._scope is None


async def test_related_drilldown_in_all_namespaces_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _drill_routes()
    routes["/apis/apps/v1/deployments"] = _list(raw_deployment("api", selector={"app": "api"}))
    async with _mount(monkeypatch, tmp_path, routes, all_namespaces=True) as mounted:
        pilot = mounted.pilot
        await _settle()
        mounted.explorer.execute_command(":deployments")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.DEPLOYMENTS
        await pilot.press("enter")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.PODS
        assert mounted.explorer._scope is not None
        assert mounted.explorer._scope.label == "deployment/api"
        headers = [str(col.label) for col in mounted.table.ordered_columns]
        assert "Namespace" in headers
        assert sorted(mounted.names()) == ["api-0", "api-1"]
        assert set(mounted.explorer._rows_by_key) == {
            "payments/api-0",
            "payments/api-1",
        }


async def test_relational_drilldowns_for_nodes_cronjobs_ingresses_and_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path, _drill_routes()) as mounted:
        pilot = mounted.pilot
        await _settle()
        # Node -> Pods across all namespaces with the Namespace column visible.
        mounted.explorer.execute_command(":nodes")
        await _settle()
        await pilot.pause()
        mounted.select_name("node-1")
        await pilot.pause()
        await pilot.press("enter")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.PODS
        assert mounted.explorer._scope is not None
        assert mounted.explorer._scope.label == "node/node-1"
        assert mounted.explorer._effective_all_namespaces() is True
        headers = [str(col.label) for col in mounted.table.ordered_columns]
        assert "Namespace" in headers
        assert sorted(mounted.names()) == [
            "alpha-0",
            "api-0",
            "db-0",
            "fluentd-0",
            "migrate-abc",
            "rs-0",
        ]
        assert set(mounted.explorer._rows_by_key) == {
            "alpha/alpha-0",
            "payments/api-0",
            "payments/db-0",
            "payments/fluentd-0",
            "payments/migrate-abc",
            "payments/rs-0",
        }
        assert mounted.explorer.query_one("#pod-panel").border_title == "Pods (node/node-1)"
        all_pod_params = [params for _, path, params in mounted.client.calls if path == _ALL_PODS]
        assert {"fieldSelector": "spec.nodeName=node-1"} in all_pod_params
        breadcrumb = mounted.explorer.query_one("#breadcrumb", Static)
        assert "all" in str(breadcrumb.render())

        # Leaving via another view keeps the scoped history entry: Backspace restores it.
        await pilot.press("N")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.NAMESPACES
        await pilot.press("backspace")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.PODS
        assert mounted.explorer._scope is not None
        assert mounted.explorer._scope.label == "node/node-1"
        assert "Namespace" in [str(c.label) for c in mounted.table.ordered_columns]
        await pilot.press("backspace")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.NODES
        assert mounted.explorer._scope is None

        # CronJob -> owned Jobs only.
        mounted.explorer.execute_command(":cronjobs")
        await _settle()
        await pilot.pause()
        await pilot.press("enter")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.JOBS
        assert mounted.explorer._scope is not None
        assert mounted.explorer._scope.label == "cronjob/nightly"
        assert mounted.names() == ["nightly-123"]
        await pilot.press("backspace")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.CRONJOBS

        # Ingress -> Services focused on the backend.
        mounted.explorer.execute_command(":ingresses")
        await _settle()
        await pilot.pause()
        await pilot.press("enter")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.SERVICES
        highlighted = mounted.explorer._highlighted_row()
        assert highlighted is not None
        assert highlighted.name == "api-svc"
        await pilot.press("backspace")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.INGRESSES


async def test_selectorless_service_and_backendless_ingress_fall_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    routes[_SERVICES] = _list(
        raw_service("api-svc", selector={"app": "api"}),
        raw_service("bare-svc", selector={}),
    )
    routes[_INGRESSES] = _list(
        _ingress("web", backend="api-svc"),
        _ingress("no-backend", backend=None),
    )
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        pilot = mounted.pilot
        await _settle()
        mounted.explorer.execute_command(":services")
        await _settle()
        await pilot.pause()
        mounted.select_name("bare-svc")
        await pilot.pause()
        await pilot.press("enter")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.SERVICES
        assert mounted.explorer.info_visible is True
        assert mounted.notifications[-1] == ("bare-svc has no selector", "warning")

        mounted.explorer.execute_command(":ingresses")
        await _settle()
        await pilot.pause()
        mounted.select_name("no-backend")
        await pilot.pause()
        await pilot.press("enter")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.INGRESSES
        assert mounted.explorer.info_visible is True
        assert mounted.notifications[-1] == ("no-backend has no backend service", "warning")


# --- test 6: argocd s key is not hijacked ----------------------------------------


def _require_extras() -> None:
    installed = {ep.name for ep in entry_points(group=ENTRY_POINT_GROUP)}
    if "argocd" not in installed:
        if os.environ.get("KUNO_REQUIRE_EXTRAS") == "1":
            pytest.fail("argocd extra not installed")
        pytest.skip("argocd extra not installed")


async def test_s_key_on_argocd_applications_is_not_cronjob_suspend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _require_extras()
    load_extras(force=True)
    app_raw: dict[str, object] = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": _meta("payments-app"),
        "spec": {
            "project": "default",
            "source": {
                "repoURL": "https://git.example/repo.git",
                "targetRevision": "HEAD",
                "path": "manifests",
            },
            "destination": {"server": "https://kubernetes.default.svc", "namespace": "payments"},
        },
        "status": {
            "sync": {"status": "OutOfSync"},
            "health": {"status": "Healthy"},
        },
    }
    routes = _base_routes()
    routes["/apis/argoproj.io/v1alpha1/namespaces/payments/applications"] = _list(app_raw)
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        pilot = mounted.pilot
        await _settle()
        mounted.explorer.execute_command(":applications")
        await _settle()
        await pilot.pause()
        assert mounted.explorer.current_view == "argocd:applications"
        await pilot.press("s")
        await _settle()
        await pilot.pause()
        assert isinstance(mounted.app.screen, ConfirmActionScreen)
        assert mounted.app.screen._title == "Sync Application"
        await pilot.press("y")
        await _settle()
        await pilot.pause()
        assert len(mounted.client.patches) == 1
        path, body, _content_type = mounted.client.patches[0]
        assert path == "/apis/argoproj.io/v1alpha1/namespaces/payments/applications/payments-app"
        assert "operation" in body
        assert mounted.notifications[-1] == (
            "Synced application/payments-app",
            "information",
        )


# --- namespace classification ----------------------------------------------------


async def test_row_namespace_for_new_rows_and_all_namespaces_columns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _all_view_routes(with_node_metrics=False)
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        pilot = mounted.pilot
        await _settle()
        for view in (
            ExplorerView.JOBS,
            ExplorerView.CRONJOBS,
            ExplorerView.DAEMONSETS,
            ExplorerView.REPLICASETS,
            ExplorerView.INGRESSES,
            ExplorerView.HPA,
            ExplorerView.ENDPOINTS,
            ExplorerView.PDB,
            ExplorerView.NETPOL,
            ExplorerView.SERVICEACCOUNTS,
            ExplorerView.ROLES,
            ExplorerView.ROLEBINDINGS,
        ):
            mounted.explorer.execute_command(f":{view.value}")
            await _settle()
            await pilot.pause()
            row = mounted.explorer._rows[0]
            assert row_namespace(row) == "payments", view.value
            headers = [col.name for col in view_spec(view, all_namespaces=True).columns]
            assert headers[0] == "Namespace"
        for view in (
            ExplorerView.NODES,
            ExplorerView.PV,
            ExplorerView.STORAGECLASSES,
            ExplorerView.CLUSTERROLES,
            ExplorerView.CLUSTERROLEBINDINGS,
        ):
            mounted.explorer.execute_command(f":{view.value}")
            await _settle()
            await pilot.pause()
            row = mounted.explorer._rows[0]
            assert row_namespace(row) == "", view.value
            headers = [col.name for col in view_spec(view, all_namespaces=True).columns]
            assert "Namespace" not in headers
