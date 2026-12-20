"""Tests for extra packages Pack B (External Secrets, Gateway API, Prometheus, KEDA)."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.fakes import FakeKubeClient

from kuno.ext import DEFAULT_EXTRA_CAPS, ActionContext, CustomRow, ExtraRegistry, ResourceAction
from kuno.models import ExplorerView, LogSource, ViewId

_ROOT = Path(__file__).resolve().parents[1]
_PACK_DIRS = (
    "kuno-external-secrets",
    "kuno-gateway-api",
    "kuno-prometheus",
    "kuno-keda",
)
for _pkg in _PACK_DIRS:
    _src = str(_ROOT / "packages" / _pkg / "src")
    if _src not in sys.path:
        sys.path.insert(0, _src)

import kuno_external_secrets  # noqa: E402
import kuno_gateway_api  # noqa: E402
import kuno_keda  # noqa: E402
import kuno_prometheus  # noqa: E402

_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)


def _registry() -> ExtraRegistry:
    reg = ExtraRegistry()
    kuno_external_secrets.register(reg)
    kuno_gateway_api.register(reg)
    kuno_prometheus.register(reg)
    kuno_keda.register(reg)
    return reg


def _make_ctx(
    *,
    raw: dict[str, object],
    row: CustomRow,
    namespace: str = "payments",
    name: str = "sample",
    client: FakeKubeClient | None = None,
) -> tuple[
    ActionContext,
    list[tuple[ViewId, str | None]],
    list[tuple[str, str]],
    FakeKubeClient,
]:
    fake = FakeKubeClient() if client is None else client
    navigated: list[tuple[ViewId, str | None]] = []
    opened_logs: list[LogSource] = []
    notifications: list[tuple[str, str]] = []

    def navigate(view: ViewId, select_name: str | None = None) -> None:
        navigated.append((view, select_name))

    ctx = ActionContext(
        client=fake,
        namespace=namespace,
        name=name,
        raw=raw,
        row=row,
        navigate=navigate,
        open_logs=opened_logs.append,
        notify=lambda message, severity: notifications.append((message, severity)),
    )
    return ctx, navigated, notifications, fake


def test_register_all_pack_b_without_collisions() -> None:
    reg = _registry()
    extras = reg.all_extras()
    assert len(extras) == 14
    view_ids = {spec.view_id for spec in extras}
    assert view_ids == {
        "external-secrets:externalsecrets",
        "external-secrets:secretstores",
        "external-secrets:clustersecretstores",
        "gateway-api:gateways",
        "gateway-api:httproutes",
        "gateway-api:grpcroutes",
        "gateway-api:referencegrants",
        "prometheus:servicemonitors",
        "prometheus:podmonitors",
        "prometheus:prometheusrules",
        "prometheus:alertmanagers",
        "keda:scaledobjects",
        "keda:scaledjobs",
        "keda:triggerauthentications",
    }
    assert {spec.group_name for spec in extras} == {
        "external-secrets",
        "gateway-api",
        "prometheus",
        "keda",
    }
    assert reg.action_for_command("force-sync") is not None

    css = reg.get_view("external-secrets:clustersecretstores")
    assert css is not None
    assert css.api_spec.namespaced is False
    assert css.capabilities == DEFAULT_EXTRA_CAPS - {"events"}


def test_externalsecrets_parse_tinting_and_edge_cases() -> None:
    spec = _registry().get_view("external-secrets:externalsecrets")
    assert spec is not None
    assert spec.command == "externalsecrets"
    assert spec.aliases == ("es", "extsecret")
    assert spec.api_spec.api_prefix == "/apis/external-secrets.io/v1"
    assert spec.api_spec.plural == "externalsecrets"
    assert spec.api_spec.k8s_kind == "ExternalSecret"
    assert [(c.title, c.key) for c in spec.columns] == [
        ("Store", "store"),
        ("Target", "target"),
        ("Status", "status"),
        ("Refresh", "refresh"),
        ("Age", "age"),
    ]

    synced = spec.parse_row(
        {
            "metadata": {
                "name": "db-creds",
                "namespace": "payments",
                "creationTimestamp": "2026-12-20T10:00:00Z",
            },
            "spec": {
                "refreshInterval": "1h",
                "secretStoreRef": {"kind": "ClusterSecretStore", "name": "vault-backend"},
                "target": {"name": "db-secret"},
            },
            "status": {
                "conditions": [
                    {
                        "type": "Ready",
                        "status": "True",
                        "reason": "SecretSynced",
                        "message": "Secret was synced",
                    }
                ]
            },
        },
        _NOW,
    )
    assert synced is not None
    assert synced.name_style == ""
    assert synced.cells["store"] == "ClusterSecretStore/va..."
    assert len(synced.cells["store"]) == 24
    assert dict(synced.details)["store"] == "ClusterSecretStore/vault-backend"
    assert synced.cells["target"] == "db-secret"
    assert synced.cells["status"] == ("SecretSynced", "green")
    assert synced.cells["refresh"] == "1h"
    assert synced.cells["age"] == "2h"
    assert dict(synced.details)["ready"] == "True"

    failing = spec.parse_row(
        {
            "metadata": {"name": "api-key", "namespace": "payments"},
            "spec": {"secretStoreRef": {"name": "aws-sm"}},
            "status": {
                "conditions": [
                    {
                        "type": "Ready",
                        "status": "False",
                        "reason": "SecretSyncedError",
                        "message": "permission denied",
                    }
                ]
            },
        },
        _NOW,
    )
    assert failing is not None
    assert failing.name_style == "bold red"
    assert failing.cells["store"] == "aws-sm"
    assert failing.cells["target"] == "api-key"
    assert failing.cells["status"] == "SecretSyncedError"

    error_reason_only = spec.parse_row(
        {
            "metadata": {"name": "weird-es", "namespace": "payments"},
            "status": {
                "conditions": [
                    {"type": "Ready", "status": "True", "reason": "SecretSyncedError"},
                ]
            },
        },
        _NOW,
    )
    assert error_reason_only is not None
    assert error_reason_only.name_style == "bold red"
    assert error_reason_only.cells["status"] == "SecretSyncedError"

    empty = spec.parse_row({"metadata": {"name": "bare"}}, _NOW)
    assert empty is not None
    assert empty.name_style == ""
    assert empty.cells["store"] == "-"
    assert empty.cells["target"] == "bare"
    assert empty.cells["status"] == "-"
    assert empty.cells["refresh"] == "-"
    assert spec.parse_row({}, _NOW) is None


@pytest.mark.asyncio
async def test_externalsecret_force_sync_and_on_select(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = _registry().get_view("external-secrets:externalsecrets")
    assert spec is not None
    action: ResourceAction = spec.actions[0]
    assert action.key == "R"
    assert action.label == "Force sync"
    assert action.command == "force-sync"
    assert spec.on_select is not None

    monkeypatch.setattr(kuno_external_secrets.time, "time", lambda: 1766232000.9)

    raw_explicit: dict[str, object] = {
        "metadata": {"name": "db-creds", "namespace": "payments"},
        "spec": {"target": {"name": "db-secret"}},
    }
    row = spec.parse_row(raw_explicit, _NOW)
    assert row is not None
    ctx, navigated, notifications, fake = _make_ctx(raw=raw_explicit, row=row, name="db-creds")

    result = await action.handler(ctx)
    assert result == "Force-synced externalsecret/db-creds"
    assert len(fake.patches) == 1
    path, body, content_type = fake.patches[0]
    assert path == "/apis/external-secrets.io/v1/namespaces/payments/externalsecrets/db-creds"
    assert content_type == "application/merge-patch+json"
    assert body == {"metadata": {"annotations": {"force-sync": "1766232000"}}}

    await spec.on_select(ctx)
    assert navigated == [(ExplorerView.SECRETS, "db-secret")]
    assert notifications == []

    raw_fallback: dict[str, object] = {"metadata": {"name": "app-env", "namespace": "payments"}}
    row_fb = spec.parse_row(raw_fallback, _NOW)
    assert row_fb is not None
    ctx_fb, nav_fb, _, _ = _make_ctx(raw=raw_fallback, row=row_fb, name="app-env")
    await spec.on_select(ctx_fb)
    assert nav_fb == [(ExplorerView.SECRETS, "app-env")]


def test_secretstores_and_clustersecretstores_parse() -> None:
    reg = _registry()
    ss_spec = reg.get_view("external-secrets:secretstores")
    css_spec = reg.get_view("external-secrets:clustersecretstores")
    assert ss_spec is not None
    assert css_spec is not None
    assert ss_spec.aliases == ("ss",)
    assert css_spec.aliases == ("css",)
    assert [(c.title, c.key) for c in ss_spec.columns] == [
        ("Provider", "provider"),
        ("Ready", "ready"),
        ("Status", "status"),
        ("Age", "age"),
    ]

    ss_row = ss_spec.parse_row(
        {
            "metadata": {
                "name": "vault-ns",
                "namespace": "payments",
                "creationTimestamp": "2026-12-20T11:00:00Z",
            },
            "spec": {"provider": {"vault": {"server": "https://vault.internal"}}},
            "status": {
                "conditions": [{"type": "Ready", "status": "True", "reason": "Valid"}],
            },
        },
        _NOW,
    )
    assert ss_row is not None
    assert ss_row.kind == "secretstore"
    assert ss_row.cells["provider"] == "vault"
    assert ss_row.cells["ready"] == "True"
    assert ss_row.cells["status"] == ("Valid", "green")
    assert ss_row.cells["age"] == "1h"

    css_row = css_spec.parse_row(
        {
            "metadata": {"name": "aws-global"},
            "spec": {"provider": {"aws": {"service": "SecretsManager"}}},
            "status": {
                "conditions": [
                    {
                        "type": "Ready",
                        "status": "False",
                        "message": "InvalidProviderConfig: missing role",
                    }
                ],
            },
        },
        _NOW,
    )
    assert css_row is not None
    assert css_row.kind == "clustersecretstore"
    assert css_row.name_style == "bold red"
    assert css_row.cells["provider"] == "aws"
    assert css_row.cells["ready"] == "False"
    assert css_row.cells["status"] == "InvalidProviderConfig: missing role"
    assert css_spec.parse_row({}, _NOW) is None


def test_gateways_parse() -> None:
    spec = _registry().get_view("gateway-api:gateways")
    assert spec is not None
    assert spec.aliases == ("gtw", "gw")
    assert spec.api_spec.api_prefix == "/apis/gateway.networking.k8s.io/v1"
    assert [(c.title, c.key) for c in spec.columns] == [
        ("Class", "class"),
        ("Addresses", "addresses"),
        ("Programmed", "programmed"),
        ("Listeners", "listeners"),
        ("Age", "age"),
    ]

    row = spec.parse_row(
        {
            "metadata": {
                "name": "edge",
                "namespace": "infra",
                "creationTimestamp": "2026-12-20T09:00:00Z",
            },
            "spec": {
                "gatewayClassName": "cilium",
                "listeners": [
                    {"name": "http", "port": 80},
                    {"name": "https", "port": 443},
                ],
            },
            "status": {
                "addresses": [{"value": "10.0.0.10"}, {"value": "10.0.0.11"}],
                "conditions": [{"type": "Programmed", "status": "True"}],
            },
        },
        _NOW,
    )
    assert row is not None
    assert row.cells == {
        "class": "cilium",
        "addresses": "10.0.0.10, 10.0.0.11",
        "programmed": "True",
        "listeners": "2",
        "age": "3h",
    }
    assert row.sort_values["listeners"] == 2

    empty = spec.parse_row({"metadata": {"name": "empty-gw"}}, _NOW)
    assert empty is not None
    assert empty.cells["class"] == "-"
    assert empty.cells["addresses"] == "-"
    assert empty.cells["programmed"] == "-"
    assert empty.cells["listeners"] == "0"
    assert spec.parse_row({}, _NOW) is None


def test_httproutes_and_grpcroutes_parse() -> None:
    reg = _registry()
    http_spec = reg.get_view("gateway-api:httproutes")
    grpc_spec = reg.get_view("gateway-api:grpcroutes")
    assert http_spec is not None
    assert grpc_spec is not None
    assert http_spec.aliases == ("httproute",)
    assert grpc_spec.aliases == ("grpcroute",)
    assert [(c.title, c.key) for c in http_spec.columns] == [
        ("Hostnames", "hostnames"),
        ("Parents", "parents"),
        ("Backends", "backends"),
        ("Age", "age"),
    ]

    http_row = http_spec.parse_row(
        {
            "metadata": {"name": "api-route", "namespace": "payments"},
            "spec": {
                "hostnames": ["api.example.com", "alt.example.com"],
                "parentRefs": [{"name": "edge", "namespace": "infra"}],
                "rules": [
                    {
                        "backendRefs": [
                            {"kind": "Bucket", "name": "static-assets"},
                            {"name": "api-svc", "port": 8080},
                        ]
                    }
                ],
            },
        },
        _NOW,
    )
    assert http_row is not None
    assert http_row.cells["hostnames"] == "api.example.com, alt.example.com"
    assert http_row.cells["parents"] == "infra/edge"
    assert http_row.cells["backends"] == "Bucket/static-assets, api-svc:8080"

    grpc_row = grpc_spec.parse_row(
        {
            "metadata": {"name": "orders-grpc", "namespace": "orders"},
            "spec": {
                "hostnames": ["grpc.example.com"],
                "parentRefs": [{"name": "edge"}],
                "rules": [
                    {"backendRefs": [{"kind": "Service", "name": "orders-svc", "port": 9090}]}
                ],
            },
        },
        _NOW,
    )
    assert grpc_row is not None
    assert grpc_row.kind == "grpcroute"
    assert grpc_row.cells["parents"] == "edge"
    assert grpc_row.cells["backends"] == "orders-svc:9090"

    empty = http_spec.parse_row({"metadata": {"name": "empty-route"}}, _NOW)
    assert empty is not None
    assert empty.cells["hostnames"] == "-"
    assert empty.cells["parents"] == "-"
    assert empty.cells["backends"] == "-"
    assert grpc_spec.parse_row({}, _NOW) is None


@pytest.mark.asyncio
async def test_httproute_on_select_service_and_warning() -> None:
    spec = _registry().get_view("gateway-api:httproutes")
    assert spec is not None
    assert spec.on_select is not None

    raw_implicit: dict[str, object] = {
        "metadata": {"name": "api-route", "namespace": "payments"},
        "spec": {
            "rules": [
                {
                    "backendRefs": [
                        {"kind": "ConfigMap", "name": "skip-me"},
                        {"name": "payments-svc", "port": 80},
                    ]
                }
            ]
        },
    }
    row = spec.parse_row(raw_implicit, _NOW)
    assert row is not None
    ctx, navigated, notifications, _ = _make_ctx(raw=raw_implicit, row=row, name="api-route")
    await spec.on_select(ctx)
    assert navigated == [(ExplorerView.SERVICES, "payments-svc")]
    assert notifications == []

    raw_explicit: dict[str, object] = {
        "metadata": {"name": "svc-route", "namespace": "payments"},
        "spec": {"rules": [{"backendRefs": [{"kind": "Service", "name": "web-svc"}]}]},
    }
    row_exp = spec.parse_row(raw_explicit, _NOW)
    assert row_exp is not None
    ctx_exp, nav_exp, notifs_exp, _ = _make_ctx(raw=raw_explicit, row=row_exp, name="svc-route")
    await spec.on_select(ctx_exp)
    assert nav_exp == [(ExplorerView.SERVICES, "web-svc")]
    assert notifs_exp == []

    raw_missing: dict[str, object] = {
        "metadata": {"name": "no-svc", "namespace": "payments"},
        "spec": {"rules": [{"backendRefs": [{"kind": "Bucket", "name": "assets"}]}]},
    }
    row_missing = spec.parse_row(raw_missing, _NOW)
    assert row_missing is not None
    ctx_m, nav_m, notifs_m, _ = _make_ctx(raw=raw_missing, row=row_missing, name="no-svc")
    await spec.on_select(ctx_m)
    assert nav_m == []
    assert len(notifs_m) == 1
    assert notifs_m[0][1] == "warning"


@pytest.mark.asyncio
async def test_httproute_on_select_skips_non_core_service_group() -> None:
    spec = _registry().get_view("gateway-api:httproutes")
    assert spec is not None
    assert spec.on_select is not None

    raw_fallthrough: dict[str, object] = {
        "metadata": {"name": "mixed-route", "namespace": "payments"},
        "spec": {
            "rules": [
                {
                    "backendRefs": [
                        {"group": "example.io", "kind": "Service", "name": "fake-svc"},
                        {"group": "", "kind": "Service", "name": "real-svc"},
                    ]
                }
            ]
        },
    }
    row_ft = spec.parse_row(raw_fallthrough, _NOW)
    assert row_ft is not None
    ctx_ft, nav_ft, notifs_ft, _ = _make_ctx(raw=raw_fallthrough, row=row_ft, name="mixed-route")
    await spec.on_select(ctx_ft)
    assert nav_ft == [(ExplorerView.SERVICES, "real-svc")]
    assert notifs_ft == []

    raw_only_non_core: dict[str, object] = {
        "metadata": {"name": "custom-svc-route", "namespace": "payments"},
        "spec": {
            "rules": [
                {"backendRefs": [{"group": "example.io", "kind": "Service", "name": "fake-svc"}]}
            ]
        },
    }
    row_nc = spec.parse_row(raw_only_non_core, _NOW)
    assert row_nc is not None
    ctx_nc, nav_nc, notifs_nc, _ = _make_ctx(
        raw=raw_only_non_core, row=row_nc, name="custom-svc-route"
    )
    await spec.on_select(ctx_nc)
    assert nav_nc == []
    assert len(notifs_nc) == 1
    assert notifs_nc[0][1] == "warning"


def test_referencegrants_parse() -> None:
    spec = _registry().get_view("gateway-api:referencegrants")
    assert spec is not None
    assert spec.aliases == ("refgrant",)
    assert spec.api_spec.api_prefix == "/apis/gateway.networking.k8s.io/v1beta1"
    assert [(c.title, c.key) for c in spec.columns] == [
        ("From", "from"),
        ("To", "to"),
        ("Age", "age"),
    ]

    row = spec.parse_row(
        {
            "metadata": {"name": "allow-gw", "namespace": "payments"},
            "spec": {
                "from": [
                    {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "namespace": "web"}
                ],
                "to": [{"group": "", "kind": "Service", "name": "api-svc"}, {"kind": "Secret"}],
            },
        },
        _NOW,
    )
    assert row is not None
    assert row.cells["from"] == "web/HTTPRoute"
    assert row.cells["to"] == "Service/api-svc, Secret"

    empty = spec.parse_row({"metadata": {"name": "empty-rg"}}, _NOW)
    assert empty is not None
    assert empty.cells["from"] == "-"
    assert empty.cells["to"] == "-"
    assert spec.parse_row({}, _NOW) is None


def test_prometheus_monitors_parse() -> None:
    reg = _registry()
    sm_spec = reg.get_view("prometheus:servicemonitors")
    pm_spec = reg.get_view("prometheus:podmonitors")
    assert sm_spec is not None
    assert pm_spec is not None
    assert sm_spec.aliases == ("sm", "smon")
    assert pm_spec.aliases == ("pm", "pmon")
    assert sm_spec.api_spec.api_prefix == "/apis/monitoring.coreos.com/v1"
    assert [(c.title, c.key) for c in sm_spec.columns] == [
        ("Endpoints", "endpoints"),
        ("Selector", "selector"),
        ("Namespaces", "namespaces"),
        ("Age", "age"),
    ]

    sm_row = sm_spec.parse_row(
        {
            "metadata": {"name": "api-sm", "namespace": "monitoring"},
            "spec": {
                "endpoints": [{"port": "metrics"}, {"port": "health"}],
                "selector": {"matchLabels": {"app": "api", "tier": "backend"}},
                "namespaceSelector": {"matchNames": ["payments", "orders"]},
            },
        },
        _NOW,
    )
    assert sm_row is not None
    assert sm_row.cells["endpoints"] == "2"
    assert sm_row.sort_values["endpoints"] == 2
    assert sm_row.cells["selector"] == "app=api, tier=backend"
    assert sm_row.cells["namespaces"] == "payments, orders"

    pm_row = pm_spec.parse_row(
        {
            "metadata": {"name": "worker-pm", "namespace": "monitoring"},
            "spec": {
                "podMetricsEndpoints": [{"port": "prom"}],
                "selector": {"matchExpressions": [{"key": "app", "operator": "Exists"}]},
                "namespaceSelector": {"any": True},
            },
        },
        _NOW,
    )
    assert pm_row is not None
    assert pm_row.kind == "podmonitor"
    assert pm_row.cells["endpoints"] == "1"
    assert pm_row.cells["selector"] == "1 expr"
    assert pm_row.cells["namespaces"] == "*"

    empty = sm_spec.parse_row({"metadata": {"name": "empty-sm"}}, _NOW)
    assert empty is not None
    assert empty.cells["endpoints"] == "0"
    assert empty.cells["selector"] == "-"
    assert empty.cells["namespaces"] == "-"
    assert pm_spec.parse_row({}, _NOW) is None


def test_prometheusrules_and_alertmanagers_parse() -> None:
    reg = _registry()
    pr_spec = reg.get_view("prometheus:prometheusrules")
    am_spec = reg.get_view("prometheus:alertmanagers")
    assert pr_spec is not None
    assert am_spec is not None
    assert pr_spec.aliases == ("promrule", "prules")
    assert am_spec.aliases == ("am",)
    assert [(c.title, c.key) for c in pr_spec.columns] == [
        ("Groups", "groups"),
        ("Rules", "rules"),
        ("Age", "age"),
    ]
    assert [(c.title, c.key) for c in am_spec.columns] == [
        ("Version", "version"),
        ("Replicas", "replicas"),
        ("Available", "available"),
        ("Age", "age"),
    ]

    pr_row = pr_spec.parse_row(
        {
            "metadata": {"name": "slo-alerts", "namespace": "monitoring"},
            "spec": {
                "groups": [
                    {"name": "api", "rules": [{"alert": "HighErr"}, {"alert": "HighLat"}]},
                    {"name": "db", "rules": [{"record": "db:qps"}]},
                ]
            },
        },
        _NOW,
    )
    assert pr_row is not None
    assert pr_row.cells["groups"] == "2"
    assert pr_row.cells["rules"] == "3"
    assert pr_row.sort_values["groups"] == 2
    assert pr_row.sort_values["rules"] == 3

    am_row = am_spec.parse_row(
        {
            "metadata": {"name": "main", "namespace": "monitoring"},
            "spec": {"version": "v0.27.0", "replicas": 3},
            "status": {"availableReplicas": 2},
        },
        _NOW,
    )
    assert am_row is not None
    assert am_row.cells["version"] == "v0.27.0"
    assert am_row.cells["replicas"] == "3"
    assert am_row.cells["available"] == "2"
    assert am_row.sort_values["replicas"] == 3
    assert am_row.sort_values["available"] == 2

    empty_am = am_spec.parse_row({"metadata": {"name": "bare-am"}}, _NOW)
    assert empty_am is not None
    assert empty_am.cells["version"] == "-"
    assert empty_am.cells["replicas"] == "-"
    assert empty_am.cells["available"] == "-"
    assert pr_spec.parse_row({}, _NOW) is None
    assert am_spec.parse_row({}, _NOW) is None


def test_scaledobjects_parse_and_tinting() -> None:
    spec = _registry().get_view("keda:scaledobjects")
    assert spec is not None
    assert spec.aliases == ("so", "keda")
    assert spec.api_spec.api_prefix == "/apis/keda.sh/v1alpha1"
    assert [(c.title, c.key) for c in spec.columns] == [
        ("Target", "target"),
        ("Min/Max", "min_max"),
        ("Triggers", "triggers"),
        ("Ready", "ready"),
        ("Active", "active"),
        ("Age", "age"),
    ]

    healthy = spec.parse_row(
        {
            "metadata": {"name": "worker-so", "namespace": "payments"},
            "spec": {
                "scaleTargetRef": {"kind": "Deployment", "name": "worker"},
                "minReplicaCount": 0,
                "maxReplicaCount": 10,
                "triggers": [{"type": "kafka"}, {"type": "prometheus"}, {"type": "kafka"}],
            },
            "status": {
                "conditions": [
                    {"type": "Ready", "status": "True"},
                    {"type": "Active", "status": "False"},
                ]
            },
        },
        _NOW,
    )
    assert healthy is not None
    assert healthy.name_style == ""
    assert healthy.cells["target"] == "Deployment/worker"
    assert healthy.cells["min_max"] == "0/10"
    assert healthy.cells["triggers"] == "kafka, prometheus"
    assert healthy.cells["ready"] == "True"
    assert healthy.cells["active"] == "False"

    unready = spec.parse_row(
        {
            "metadata": {"name": "broken-so", "namespace": "payments"},
            "spec": {"scaleTargetRef": {"name": "api"}, "maxReplicaCount": 5},
            "status": {"conditions": [{"type": "Ready", "status": "False"}]},
        },
        _NOW,
    )
    assert unready is not None
    assert unready.name_style == "bold red"
    assert unready.cells["target"] == "api"
    assert unready.cells["min_max"] == "-/5"

    empty = spec.parse_row({"metadata": {"name": "bare-so"}}, _NOW)
    assert empty is not None
    assert empty.name_style == ""
    assert empty.cells["target"] == "-"
    assert empty.cells["min_max"] == "-/-"
    assert empty.cells["triggers"] == "-"
    assert empty.cells["ready"] == "-"
    assert empty.cells["active"] == "-"
    assert spec.parse_row({}, _NOW) is None


@pytest.mark.asyncio
async def test_scaledobject_on_select_navigation_and_warning() -> None:
    spec = _registry().get_view("keda:scaledobjects")
    assert spec is not None
    assert spec.on_select is not None

    raw_dep: dict[str, object] = {
        "metadata": {"name": "dep-so", "namespace": "payments"},
        "spec": {"scaleTargetRef": {"name": "api"}},
    }
    row_dep = spec.parse_row(raw_dep, _NOW)
    assert row_dep is not None
    ctx_dep, nav_dep, notifs_dep, _ = _make_ctx(raw=raw_dep, row=row_dep, name="dep-so")
    await spec.on_select(ctx_dep)
    assert nav_dep == [(ExplorerView.DEPLOYMENTS, "api")]
    assert notifs_dep == []

    raw_sts: dict[str, object] = {
        "metadata": {"name": "sts-so", "namespace": "payments"},
        "spec": {"scaleTargetRef": {"kind": "StatefulSet", "name": "consumer"}},
    }
    row_sts = spec.parse_row(raw_sts, _NOW)
    assert row_sts is not None
    ctx_sts, nav_sts, notifs_sts, _ = _make_ctx(raw=raw_sts, row=row_sts, name="sts-so")
    await spec.on_select(ctx_sts)
    assert nav_sts == [(ExplorerView.STATEFULSETS, "consumer")]
    assert notifs_sts == []

    raw_missing: dict[str, object] = {"metadata": {"name": "no-target", "namespace": "payments"}}
    row_missing = spec.parse_row(raw_missing, _NOW)
    assert row_missing is not None
    ctx_m, nav_m, notifs_m, _ = _make_ctx(raw=raw_missing, row=row_missing, name="no-target")
    await spec.on_select(ctx_m)
    assert nav_m == []
    assert len(notifs_m) == 1
    assert notifs_m[0][1] == "warning"


def test_scaledjobs_and_triggerauthentications_parse() -> None:
    reg = _registry()
    sj_spec = reg.get_view("keda:scaledjobs")
    ta_spec = reg.get_view("keda:triggerauthentications")
    assert sj_spec is not None
    assert ta_spec is not None
    assert sj_spec.aliases == ("sj",)
    assert ta_spec.aliases == ("ta",)
    assert [(c.title, c.key) for c in sj_spec.columns] == [
        ("Max", "max"),
        ("Triggers", "triggers"),
        ("Ready", "ready"),
        ("Paused", "paused"),
        ("Age", "age"),
    ]
    assert [(c.title, c.key) for c in ta_spec.columns] == [
        ("Secret Refs", "secret_refs"),
        ("Pod Identity", "pod_identity"),
        ("Age", "age"),
    ]

    sj_row = sj_spec.parse_row(
        {
            "metadata": {
                "name": "batch-sj",
                "namespace": "payments",
                "annotations": {"autoscaling.keda.sh/paused": "true"},
            },
            "spec": {"maxReplicaCount": 20, "triggers": [{"type": "rabbitmq"}]},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        },
        _NOW,
    )
    assert sj_row is not None
    assert sj_row.cells["max"] == "20"
    assert sj_row.sort_values["max"] == 20
    assert sj_row.cells["triggers"] == "rabbitmq"
    assert sj_row.cells["ready"] == "True"
    assert sj_row.cells["paused"] == "true"

    ta_row = ta_spec.parse_row(
        {
            "metadata": {"name": "kafka-auth", "namespace": "payments"},
            "spec": {
                "secretTargetRef": [
                    {"name": "kafka-creds", "key": "sasl"},
                    {"name": "tls-secret"},
                ],
                "podIdentity": {"provider": "aws"},
            },
        },
        _NOW,
    )
    assert ta_row is not None
    assert ta_row.cells == {
        "secret_refs": "kafka-creds/sasl, tls-secret",
        "pod_identity": "aws",
        "age": "-",
    }

    empty_ta = ta_spec.parse_row({"metadata": {"name": "bare-ta"}}, _NOW)
    assert empty_ta is not None
    assert empty_ta.cells == {
        "secret_refs": "-",
        "pod_identity": "-",
        "age": "-",
    }
    assert sj_spec.parse_row({}, _NOW) is None
    assert ta_spec.parse_row({}, _NOW) is None
