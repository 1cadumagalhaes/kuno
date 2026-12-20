"""Tests for extra packages Pack A (Argo CD, Workflows, Rollouts, Traefik, cert-manager)."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.fakes import FakeKubeClient

from kuno.ext import DEFAULT_EXTRA_CAPS, ActionContext, CustomRow, ExtraRegistry, ResourceAction
from kuno.models import ExplorerView, LogSource, ViewId, WorkloadSource

_ROOT = Path(__file__).resolve().parents[1]
_PACK_DIRS = (
    "kuno-argocd",
    "kuno-argo-workflows",
    "kuno-argo-rollouts",
    "kuno-traefik",
    "kuno-cert-manager",
)
for _pkg in _PACK_DIRS:
    _src = str(_ROOT / "packages" / _pkg / "src")
    if _src not in sys.path:
        sys.path.insert(0, _src)

import kuno_argo_rollouts  # noqa: E402
import kuno_argo_workflows  # noqa: E402
import kuno_argocd  # noqa: E402
import kuno_cert_manager  # noqa: E402
import kuno_traefik  # noqa: E402

_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)


def _registry() -> ExtraRegistry:
    reg = ExtraRegistry()
    kuno_argocd.register(reg)
    kuno_argo_workflows.register(reg)
    kuno_argo_rollouts.register(reg)
    kuno_traefik.register(reg)
    kuno_cert_manager.register(reg)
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
    list[LogSource],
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
    return ctx, navigated, opened_logs, notifications, fake


def test_register_all_pack_a_without_collisions() -> None:
    reg = _registry()
    extras = reg.all_extras()
    assert len(extras) == 17
    view_ids = {spec.view_id for spec in extras}
    assert view_ids == {
        "argocd:applications",
        "argocd:applicationsets",
        "argocd:appprojects",
        "argo-workflows:workflows",
        "argo-workflows:cronworkflows",
        "argo-workflows:workflowtemplates",
        "argo-rollouts:rollouts",
        "argo-rollouts:analysisruns",
        "traefik:ingressroutes",
        "traefik:ingressroutetcps",
        "traefik:middlewares",
        "traefik:tlsstores",
        "cert-manager:certificates",
        "cert-manager:certificaterequests",
        "cert-manager:issuers",
        "cert-manager:clusterissuers",
        "cert-manager:challenges",
    }
    assert reg.action_for_command("argocd-sync") is not None
    assert reg.action_for_command("argocd-refresh") is not None

    cluster_issuers = reg.get_view("cert-manager:clusterissuers")
    assert cluster_issuers is not None
    assert cluster_issuers.api_spec.namespaced is False
    assert cluster_issuers.capabilities == DEFAULT_EXTRA_CAPS - {"events"}

    workflows = reg.get_view("argo-workflows:workflows")
    assert workflows is not None
    assert workflows.capabilities == DEFAULT_EXTRA_CAPS


def test_argocd_applications_parse_and_tinting() -> None:
    spec = _registry().get_view("argocd:applications")
    assert spec is not None
    assert [(c.title, c.key, c.sortable) for c in spec.columns] == [
        ("Sync", "sync", True),
        ("Health", "health", True),
        ("Project", "project", False),
        ("Repo", "repo", False),
        ("Revision", "revision", False),
        ("Age", "age", True),
    ]
    assert spec.aliases == ("apps", "app")

    healthy = spec.parse_row(
        {
            "metadata": {
                "name": "web",
                "namespace": "argocd",
                "creationTimestamp": "2026-12-20T10:00:00Z",
            },
            "spec": {
                "project": "default",
                "source": {
                    "repoURL": "https://github.com/org/gitops-very-long-repository-name-example.git",
                    "targetRevision": "main",
                },
            },
            "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}},
        },
        _NOW,
    )
    assert healthy is not None
    assert healthy.name_style == ""
    assert healthy.cells["sync"] == ("Synced", "green")
    assert healthy.cells["health"] == ("Healthy", "green")
    assert healthy.cells["project"] == "default"
    assert isinstance(healthy.cells["repo"], str)
    assert healthy.cells["repo"].endswith("...")
    assert len(healthy.cells["repo"]) <= 20
    assert "https://" not in healthy.cells["repo"]
    assert (
        dict(healthy.details)["repo"]
        == "https://github.com/org/gitops-very-long-repository-name-example.git"
    )
    assert healthy.cells["revision"] == "main"
    assert healthy.cells["age"] == "2h"
    assert healthy.sort_values == {"sync": "Synced", "health": "Healthy", "age": 7200}

    degraded = spec.parse_row(
        {
            "metadata": {"name": "api", "namespace": "argocd"},
            "spec": {"sources": [{"repoURL": "https://git/repo", "targetRevision": "v2"}]},
            "status": {"sync": {"status": "OutOfSync"}, "health": {"status": "Degraded"}},
        },
        _NOW,
    )
    assert degraded is not None
    assert degraded.name_style == "bold red"
    assert degraded.cells["sync"] == ("OutOfSync", "yellow")
    assert degraded.cells["health"] == ("Degraded", "bold red")
    assert degraded.cells["repo"] == "git/repo"
    assert dict(degraded.details)["repo"] == "https://git/repo"

    missing = spec.parse_row(
        {
            "metadata": {"name": "worker", "namespace": "argocd"},
            "status": {"health": {"status": "Missing"}},
        },
        _NOW,
    )
    assert missing is not None
    assert missing.name_style == "bold red"
    assert spec.parse_row({"metadata": {}}, _NOW) is None


def test_argocd_applicationsets_and_appprojects() -> None:
    reg = _registry()
    appset_spec = reg.get_view("argocd:applicationsets")
    assert appset_spec is not None
    appset = appset_spec.parse_row(
        {
            "metadata": {
                "name": "fleet",
                "namespace": "argocd",
                "creationTimestamp": "2026-12-20T11:30:00Z",
            },
            "spec": {"generators": [{"git": {}}, {"list": {}}, {"git": {}}]},
            "status": {"conditions": [{"type": "ErrorOccurred", "status": "False"}]},
        },
        _NOW,
    )
    assert appset is not None
    assert appset.cells == {
        "generators": "git, list",
        "conditions": "ErrorOccurred=False",
        "age": "30m",
    }
    empty_appset = appset_spec.parse_row({"metadata": {"name": "empty"}}, _NOW)
    assert empty_appset is not None
    assert empty_appset.cells["generators"] == "-"
    assert empty_appset.cells["conditions"] == "-"

    proj_spec = reg.get_view("argocd:appprojects")
    assert proj_spec is not None
    proj = proj_spec.parse_row(
        {
            "metadata": {"name": "payments", "namespace": "argocd"},
            "spec": {
                "sourceRepos": ["https://github.com/org/*"],
                "destinations": [{"namespace": "payments", "server": "https://kubernetes.default"}],
            },
        },
        _NOW,
    )
    assert proj is not None
    assert proj.cells["source_repos"] == "https://github.co..."
    assert len(proj.cells["source_repos"]) <= 20
    assert dict(proj.details)["source repos"] == "https://github.com/org/*"
    assert proj.cells["destinations"] == "payments@https://kubernetes.default"
    empty_proj = proj_spec.parse_row({"metadata": {"name": "blank"}}, _NOW)
    assert empty_proj is not None
    assert empty_proj.cells["source_repos"] == "-"
    assert empty_proj.cells["destinations"] == "-"


async def test_argocd_actions_patch_requests() -> None:
    reg = _registry()
    spec = reg.get_view("argocd:applications")
    assert spec is not None
    actions: dict[str, ResourceAction] = {
        a.command: a for a in spec.actions if a.command is not None
    }
    raw: dict[str, object] = {"metadata": {"name": "web", "namespace": "argocd"}}
    row = spec.parse_row(raw, _NOW)
    assert row is not None

    ctx, _, _, _, fake = _make_ctx(raw=raw, row=row, namespace="argocd", name="web")
    sync_action = actions["argocd-sync"]
    assert sync_action.key == "s"
    assert sync_action.confirm_title == "Sync Application"
    assert sync_action.confirm_message == "Trigger Argo CD sync (prune=false)?"
    assert await sync_action.handler(ctx) == "Synced application/web"

    refresh_action = actions["argocd-refresh"]
    assert refresh_action.key == "R"
    assert await refresh_action.handler(ctx) == "Refreshed application/web"

    expected_path = "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/web"
    assert fake.patches == [
        (
            expected_path,
            {"operation": {"initiatedBy": {"username": "kuno"}, "sync": {"prune": False}}},
            "application/merge-patch+json",
        ),
        (
            expected_path,
            {"metadata": {"annotations": {"argocd.argoproj.io/refresh": "hard"}}},
            "application/merge-patch+json",
        ),
    ]


def test_argo_workflows_parse_all_views() -> None:
    reg = _registry()
    wf_spec = reg.get_view("argo-workflows:workflows")
    assert wf_spec is not None
    failed = wf_spec.parse_row(
        {
            "metadata": {
                "name": "etl-failed",
                "namespace": "batch",
                "creationTimestamp": "2026-12-20T11:00:00Z",
            },
            "status": {
                "phase": "Failed",
                "progress": "2/5",
                "startedAt": "2026-12-20T11:00:00Z",
                "finishedAt": "2026-12-20T11:02:00Z",
                "message": "step exploded",
            },
        },
        _NOW,
    )
    assert failed is not None
    assert failed.name_style == "bold red"
    assert failed.cells == {
        "phase": "Failed",
        "progress": "2/5",
        "duration": "2m",
        "message": "step exploded",
        "age": "1h",
    }

    succeeded = wf_spec.parse_row(
        {
            "metadata": {"name": "etl-ok", "namespace": "batch"},
            "status": {"phase": "Succeeded", "startedAt": "2026-12-20T11:59:00Z"},
        },
        _NOW,
    )
    assert succeeded is not None
    assert succeeded.name_style == "dim green"
    assert succeeded.cells["duration"] == "1m"

    cwf_spec = reg.get_view("argo-workflows:cronworkflows")
    assert cwf_spec is not None
    cwf = cwf_spec.parse_row(
        {
            "metadata": {"name": "nightly", "namespace": "batch"},
            "spec": {"schedule": "0 2 * * *", "suspend": True},
            "status": {"active": [{"name": "nightly-1"}], "lastScheduledTime": "2026-12-20T02:00Z"},
        },
        _NOW,
    )
    assert cwf is not None
    assert cwf.cells["schedule"] == "0 2 * * *"
    assert cwf.cells["suspended"] == "True"
    assert cwf.cells["active"] == "1"
    assert cwf.cells["last_run"] == "2026-12-20T02:00Z"

    tmpl_spec = reg.get_view("argo-workflows:workflowtemplates")
    assert tmpl_spec is not None
    tmpl = tmpl_spec.parse_row(
        {
            "metadata": {"name": "build", "namespace": "batch"},
            "spec": {"entrypoint": "main", "templates": [{"name": "main"}, {"name": "test"}]},
        },
        _NOW,
    )
    assert tmpl is not None
    assert tmpl.cells["entrypoint"] == "main"
    assert tmpl.cells["templates"] == "2"


@pytest.mark.parametrize("via_action", [False, True])
async def test_argo_workflow_logs_action_and_empty_warning(*, via_action: bool) -> None:
    spec = _registry().get_view("argo-workflows:workflows")
    assert spec is not None
    handler = spec.actions[0].handler if via_action else spec.on_select
    assert handler is not None
    if via_action:
        assert spec.actions[0].key == "l"
        assert spec.actions[0].refresh_after is False

    raw: dict[str, object] = {"metadata": {"name": "etl-1", "namespace": "batch"}}
    row = spec.parse_row(raw, _NOW)
    assert row is not None

    fake = FakeKubeClient(
        json_routes={
            "/api/v1/namespaces/batch/pods": {
                "items": [
                    {"metadata": {"name": "etl-1-step-b"}},
                    {"metadata": {"name": "etl-1-step-a"}},
                ]
            }
        }
    )
    ctx, _, opened_logs, notifications, _ = _make_ctx(
        raw=raw, row=row, namespace="batch", name="etl-1", client=fake
    )
    assert await handler(ctx) is None
    assert notifications == []
    assert fake.calls == [
        (
            "GET_JSON",
            "/api/v1/namespaces/batch/pods",
            {"labelSelector": "workflows.argoproj.io/workflow=etl-1"},
        )
    ]
    assert opened_logs == [
        WorkloadSource(
            workload_kind="workflow",
            name="etl-1",
            pod_names=("etl-1-step-a", "etl-1-step-b"),
            namespace="batch",
        )
    ]

    empty_client = FakeKubeClient(json_routes={"/api/v1/namespaces/batch/pods": {"items": []}})
    ctx_empty, _, logs_empty, warns, _ = _make_ctx(
        raw=raw, row=row, namespace="batch", name="etl-1", client=empty_client
    )
    assert await handler(ctx_empty) is None
    assert logs_empty == []
    assert warns == [("No pods found for workflow/etl-1", "warning")]


def test_argo_rollouts_parse_all_views() -> None:
    reg = _registry()
    ro_spec = reg.get_view("argo-rollouts:rollouts")
    assert ro_spec is not None
    healthy = ro_spec.parse_row(
        {
            "metadata": {"name": "checkout", "namespace": "shop"},
            "spec": {"replicas": 4, "strategy": {"canary": {}}},
            "status": {
                "readyReplicas": 4,
                "phase": "Healthy",
                "canary": {"weights": {"canary": {"weight": 25}}},
            },
        },
        _NOW,
    )
    assert healthy is not None
    assert healthy.name_style == ""
    assert healthy.cells["ready"] == "4/4"
    assert healthy.cells["strategy"] == "Canary"
    assert healthy.cells["phase"] == ("Healthy", "green")
    assert healthy.cells["weight"] == "25%"

    degraded = ro_spec.parse_row(
        {
            "metadata": {"name": "cart", "namespace": "shop"},
            "spec": {"replicas": 2, "strategy": {"blueGreen": {}}},
            "status": {"readyReplicas": 0, "phase": "Degraded"},
        },
        _NOW,
    )
    assert degraded is not None
    assert degraded.name_style == "bold red"
    assert degraded.cells["strategy"] == "BlueGreen"
    assert degraded.cells["weight"] == "-"

    ar_spec = reg.get_view("argo-rollouts:analysisruns")
    assert ar_spec is not None
    run = ar_spec.parse_row(
        {
            "metadata": {"name": "checkout-ar", "namespace": "shop"},
            "status": {
                "phase": "Successful",
                "message": "all checks ok",
                "metricResults": [
                    {"name": "error-rate", "phase": "Successful"},
                    {"name": "latency", "phase": "Failed"},
                ],
            },
        },
        _NOW,
    )
    assert run is not None
    assert run.cells["phase"] == "Successful"
    assert run.cells["metrics"] == "1/2"
    assert run.cells["message"] == "all checks ok"


def test_traefik_parse_all_views() -> None:
    reg = _registry()
    ir_spec = reg.get_view("traefik:ingressroutes")
    assert ir_spec is not None
    ir = ir_spec.parse_row(
        {
            "metadata": {"name": "api-route", "namespace": "edge"},
            "spec": {
                "entryPoints": ["websecure"],
                "tls": {"secretName": "api-tls"},
                "routes": [
                    {
                        "match": "Host(`api.example.com`)",
                        "middlewares": [{"name": "rate-limit"}],
                        "services": [{"name": "api-svc", "port": 80}],
                    }
                ],
            },
        },
        _NOW,
    )
    assert ir is not None
    assert ir.cells["entrypoints"] == "websecure"
    assert ir.cells["routes"] == "Host(`api.example.com`)"
    assert ir.cells["tls"] == "api-tls"
    assert ir.cells["middlewares"] == "rate-limit"

    irtcp_spec = reg.get_view("traefik:ingressroutetcps")
    assert irtcp_spec is not None
    irtcp = irtcp_spec.parse_row(
        {
            "metadata": {"name": "pg-tcp", "namespace": "edge"},
            "spec": {
                "entryPoints": ["postgres"],
                "tls": {"certResolver": "le"},
                "routes": [{"match": "HostSNI(`db.example.com`)"}],
            },
        },
        _NOW,
    )
    assert irtcp is not None
    assert irtcp.cells["entrypoints"] == "postgres"
    assert irtcp.cells["tls"] == "le"

    mw_spec = reg.get_view("traefik:middlewares")
    assert mw_spec is not None
    mw = mw_spec.parse_row(
        {"metadata": {"name": "rate-limit"}, "spec": {"rateLimit": {"average": 100}}},
        _NOW,
    )
    assert mw is not None
    assert mw.cells["type"] == "rateLimit"

    tls_spec = reg.get_view("traefik:tlsstores")
    assert tls_spec is not None
    store = tls_spec.parse_row(
        {
            "metadata": {"name": "default"},
            "spec": {"defaultCertificate": {"secretName": "wildcard-tls"}},
        },
        _NOW,
    )
    assert store is not None
    assert store.cells["default_cert"] == "wildcard-tls"


async def test_traefik_ingressroute_on_select() -> None:
    spec = _registry().get_view("traefik:ingressroutes")
    assert spec is not None
    assert spec.on_select is not None

    raw: dict[str, object] = {
        "metadata": {"name": "api-route", "namespace": "edge"},
        "spec": {
            "routes": [
                {
                    "services": [
                        {"kind": "TraefikService", "name": "weighted"},
                        {"name": "api-svc"},
                    ]
                }
            ]
        },
    }
    row = spec.parse_row(raw, _NOW)
    assert row is not None
    ctx, navigated, _, warns, _ = _make_ctx(raw=raw, row=row, namespace="edge", name="api-route")
    await spec.on_select(ctx)
    assert navigated == [(ExplorerView.SERVICES, "api-svc")]
    assert warns == []

    no_svc_raw: dict[str, object] = {
        "metadata": {"name": "empty-route", "namespace": "edge"},
        "spec": {"routes": [{"services": [{"kind": "TraefikService", "name": "weighted"}]}]},
    }
    no_svc_row = spec.parse_row(no_svc_raw, _NOW)
    assert no_svc_row is not None
    ctx_none, nav_none, _, warns_none, _ = _make_ctx(
        raw=no_svc_raw, row=no_svc_row, namespace="edge", name="empty-route"
    )
    await spec.on_select(ctx_none)
    assert nav_none == []
    assert warns_none == [("No backend service found for ingressroute/empty-route", "warning")]


def test_cert_manager_parse_all_views() -> None:
    reg = _registry()
    cert_spec = reg.get_view("cert-manager:certificates")
    assert cert_spec is not None
    cert = cert_spec.parse_row(
        {
            "metadata": {"name": "tls-web", "namespace": "edge"},
            "spec": {
                "secretName": "tls-web-secret",
                "issuerRef": {"kind": "ClusterIssuer", "name": "letsencrypt"},
            },
            "status": {
                "notAfter": "2027-03-01T00:00:00Z",
                "conditions": [{"type": "Ready", "status": "False"}],
            },
        },
        _NOW,
    )
    assert cert is not None
    assert cert.name_style == "bold red"
    assert cert.cells["ready"] == "False"
    assert cert.cells["secret"] == "tls-web-secret"  # noqa: S105
    assert cert.cells["issuer"] == "ClusterIssuer/letsencrypt"
    assert cert.cells["not_after"] == "2027-03-01"
    assert dict(cert.details)["not after"] == "2027-03-01T00:00:00Z"

    long_issuer = cert_spec.parse_row(
        {
            "metadata": {"name": "tls-long", "namespace": "edge"},
            "spec": {
                "secretName": "tls-long-very-secret-name",
                "issuerRef": {"kind": "ClusterIssuer", "name": "letsencrypt-production-v2"},
            },
            "status": {
                "notAfter": "2027-06-15T12:30:00Z",
                "conditions": [{"type": "Ready", "status": "True"}],
            },
        },
        _NOW,
    )
    assert long_issuer is not None
    assert isinstance(long_issuer.cells["issuer"], str)
    assert len(long_issuer.cells["issuer"]) == 25
    assert long_issuer.cells["issuer"].endswith("...")
    assert dict(long_issuer.details)["issuer"] == "ClusterIssuer/letsencrypt-production-v2"
    assert dict(long_issuer.details)["secret"] == "tls-long-very-secret-name"  # noqa: S105
    assert long_issuer.cells["not_after"] == "2027-06-15"
    assert dict(long_issuer.details)["not after"] == "2027-06-15T12:30:00Z"

    cr_spec = reg.get_view("cert-manager:certificaterequests")
    assert cr_spec is not None
    cr = cr_spec.parse_row(
        {
            "metadata": {"name": "tls-web-1", "namespace": "edge"},
            "spec": {"issuerRef": {"kind": "Issuer", "name": "selfsigned"}},
            "status": {
                "conditions": [
                    {"type": "Approved", "status": "True"},
                    {"type": "Ready", "status": "True"},
                ]
            },
        },
        _NOW,
    )
    assert cr is not None
    assert cr.cells["approved"] == "True"
    assert cr.cells["ready"] == "True"
    assert cr.cells["issuer"] == "Issuer/selfsigned"

    for view_id, expected_kind in (
        ("cert-manager:issuers", "issuer"),
        ("cert-manager:clusterissuers", "clusterissuer"),
    ):
        issuer_spec = reg.get_view(view_id)
        assert issuer_spec is not None
        issuer = issuer_spec.parse_row(
            {
                "metadata": {"name": "le-prod"},
                "spec": {"acme": {}},
                "status": {
                    "conditions": [
                        {
                            "type": "Ready",
                            "status": "True",
                            "message": "The ACME account was registered",
                        }
                    ]
                },
            },
            _NOW,
        )
        assert issuer is not None
        assert issuer.kind == expected_kind
        assert issuer.cells["ready"] == "True"
        assert issuer.cells["type"] == "acme"
        assert issuer.cells["status"] == "The ACME account was registered"

    ch_spec = reg.get_view("cert-manager:challenges")
    assert ch_spec is not None
    challenge = ch_spec.parse_row(
        {
            "metadata": {"name": "ch-1", "namespace": "edge"},
            "spec": {"dnsName": "api.example.com", "solver": {"http01": {}}},
            "status": {"state": "pending", "reason": "Waiting for HTTP-01 propagation"},
        },
        _NOW,
    )
    assert challenge is not None
    assert challenge.cells["state"] == "pending"
    assert challenge.cells["domain"] == "api.example.com"
    assert challenge.cells["solver"] == "http01"
    assert challenge.cells["reason"] == "Waiting for HTTP-01 propagation"


async def test_cert_manager_certificate_on_select() -> None:
    spec = _registry().get_view("cert-manager:certificates")
    assert spec is not None
    assert spec.on_select is not None

    raw: dict[str, object] = {
        "metadata": {"name": "tls-web", "namespace": "edge"},
        "spec": {"secretName": "tls-web-secret"},
        "status": {"conditions": [{"type": "Ready", "status": "True"}]},
    }
    row = spec.parse_row(raw, _NOW)
    assert row is not None
    assert row.name_style == ""

    ctx, navigated, _, warns, _ = _make_ctx(raw=raw, row=row, namespace="edge", name="tls-web")
    await spec.on_select(ctx)
    assert navigated == [(ExplorerView.SECRETS, "tls-web-secret")]
    assert warns == []

    missing_raw: dict[str, object] = {"metadata": {"name": "no-secret", "namespace": "edge"}}
    missing_row = spec.parse_row(missing_raw, _NOW)
    assert missing_row is not None
    ctx_missing, nav_missing, _, warns_missing, _ = _make_ctx(
        raw=missing_raw, row=missing_row, namespace="edge", name="no-secret"
    )
    await spec.on_select(ctx_missing)
    assert nav_missing == []
    assert warns_missing == [("No secret configured for certificate/no-secret", "warning")]
