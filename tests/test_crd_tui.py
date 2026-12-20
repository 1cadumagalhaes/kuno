"""Self-contained real-terminal tests for CRD browser, extras, actions, and drilldowns."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import pytest
from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import Generator

pytestmark = pytest.mark.terminal

REPO_ROOT = Path(__file__).resolve().parent.parent
NAMESPACE = "storefront"
CONTEXT_NAME = "demo-cluster"
TERMINAL_SIZE = "118x36"
ENTRY_POINT_GROUP = "kuno.extras"
EXPECTED_ENTRY_POINTS: frozenset[str] = frozenset(
    {
        "argocd",
        "argo-workflows",
        "argo-rollouts",
        "traefik",
        "cert-manager",
        "external-secrets",
        "gateway-api",
        "prometheus",
        "keda",
    }
)
CRDS_PATH = "/apis/apiextensions.k8s.io/v1/customresourcedefinitions"
APPS_PATH = f"/apis/argoproj.io/v1alpha1/namespaces/{NAMESPACE}/applications"
WORKFLOWS_PATH = f"/apis/argoproj.io/v1alpha1/namespaces/{NAMESPACE}/workflows"
ROLLOUTS_PATH = f"/apis/argoproj.io/v1alpha1/namespaces/{NAMESPACE}/rollouts"
CERTS_PATH = f"/apis/cert-manager.io/v1/namespaces/{NAMESPACE}/certificates"
EXTERNAL_SECRETS_PATH = f"/apis/external-secrets.io/v1/namespaces/{NAMESPACE}/externalsecrets"
INGRESSROUTES_PATH = f"/apis/traefik.io/v1alpha1/namespaces/{NAMESPACE}/ingressroutes"
HTTPROUTES_PATH = f"/apis/gateway.networking.k8s.io/v1/namespaces/{NAMESPACE}/httproutes"
SERVICEMONITORS_PATH = f"/apis/monitoring.coreos.com/v1/namespaces/{NAMESPACE}/servicemonitors"
SCALEDOBJECTS_PATH = f"/apis/keda.sh/v1alpha1/namespaces/{NAMESPACE}/scaledobjects"
WIDGETS_PATH = f"/apis/example.io/v1/namespaces/{NAMESPACE}/widgets"


def _iso_ago(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _status_404(message: str) -> dict[str, Any]:
    return {
        "kind": "Status",
        "apiVersion": "v1",
        "status": "Failure",
        "message": message,
        "reason": "NotFound",
        "code": 404,
    }


def _meta(name: str, *, namespace: str | None = NAMESPACE, minutes_ago: int = 15) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "name": name,
        "uid": f"uid-{name}",
        "creationTimestamp": _iso_ago(minutes_ago),
    }
    if namespace is not None:
        metadata["namespace"] = namespace
    return metadata


def _build_routes() -> dict[str, dict[str, Any]]:
    started_at = _iso_ago(12)
    return {
        "/api/v1/namespaces": {
            "items": [
                {"metadata": _meta("default", namespace=None, minutes_ago=600)},
                {"metadata": _meta("kube-system", namespace=None, minutes_ago=600)},
                {"metadata": _meta(NAMESPACE, namespace=None, minutes_ago=300)},
            ]
        },
        f"/api/v1/namespaces/{NAMESPACE}/services": {
            "items": [
                {
                    "metadata": _meta("checkout-svc", minutes_ago=120),
                    "spec": {
                        "type": "ClusterIP",
                        "clusterIP": "10.96.10.20",
                        "ports": [{"name": "http", "port": 8080, "targetPort": 8080}],
                        "selector": {"app": "storefront"},
                    },
                }
            ]
        },
        f"/api/v1/namespaces/{NAMESPACE}/secrets": {
            "items": [
                {
                    "metadata": _meta("payments-tls", minutes_ago=240),
                    "type": "kubernetes.io/tls",
                    "data": {"tls.crt": "Y2VydA==", "tls.key": "a2V5"},
                },
                {
                    "metadata": _meta("db-creds", minutes_ago=200),
                    "type": "Opaque",
                    "data": {"username": "YXBw", "password": "c2VjcmV0"},
                },
            ]
        },
        f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments": {
            "items": [
                {
                    "metadata": _meta("worker-deploy", minutes_ago=180),
                    "spec": {"replicas": 2, "selector": {"matchLabels": {"app": "worker"}}},
                    "status": {
                        "replicas": 2,
                        "readyReplicas": 2,
                        "updatedReplicas": 2,
                        "availableReplicas": 2,
                    },
                }
            ]
        },
        CRDS_PATH: {
            "items": [
                {
                    "metadata": _meta("applications.argoproj.io", namespace=None, minutes_ago=500),
                    "spec": {
                        "group": "argoproj.io",
                        "scope": "Namespaced",
                        "names": {
                            "kind": "Application",
                            "plural": "applications",
                            "singular": "application",
                        },
                        "versions": [
                            {
                                "name": "v1alpha1",
                                "served": True,
                                "storage": True,
                                "additionalPrinterColumns": [
                                    {
                                        "name": "Sync",
                                        "type": "string",
                                        "jsonPath": ".status.sync.status",
                                    }
                                ],
                            }
                        ],
                    },
                },
                {
                    "metadata": _meta("widgets.example.io", namespace=None, minutes_ago=400),
                    "spec": {
                        "group": "example.io",
                        "scope": "Namespaced",
                        "names": {
                            "kind": "Widget",
                            "plural": "widgets",
                            "singular": "widget",
                        },
                        "versions": [
                            {
                                "name": "v1",
                                "served": True,
                                "storage": True,
                                "additionalPrinterColumns": [
                                    {
                                        "name": "Phase",
                                        "type": "string",
                                        "jsonPath": ".status.phase",
                                    },
                                    {
                                        "name": "Tier",
                                        "type": "string",
                                        "jsonPath": ".spec.tier",
                                    },
                                    {
                                        "name": "Replicas",
                                        "type": "integer",
                                        "jsonPath": ".spec.replicas",
                                    },
                                ],
                            }
                        ],
                    },
                },
            ]
        },
        APPS_PATH: {
            "items": [
                {
                    "metadata": _meta("payments-app", minutes_ago=90),
                    "spec": {
                        "project": "prod",
                        "source": {
                            "repoURL": "https://github.com/org/storefront",
                            "targetRevision": "main",
                        },
                    },
                    "status": {
                        "sync": {"status": "Synced"},
                        "health": {"status": "Healthy"},
                    },
                },
                {
                    "metadata": _meta("billing-app", minutes_ago=45),
                    "spec": {
                        "project": "prod",
                        "source": {
                            "repoURL": "https://github.com/org/billing",
                            "targetRevision": "v2.1.0",
                        },
                    },
                    "status": {
                        "sync": {"status": "OutOfSync"},
                        "health": {"status": "Degraded"},
                    },
                },
            ]
        },
        WORKFLOWS_PATH: {
            "items": [
                {
                    "metadata": _meta("etl-daily", minutes_ago=12),
                    "spec": {"entrypoint": "main"},
                    "status": {
                        "phase": "Running",
                        "progress": "3/5",
                        "startedAt": started_at,
                        "message": "processing batch",
                    },
                }
            ]
        },
        CERTS_PATH: {
            "items": [
                {
                    "metadata": _meta("payments-tls", minutes_ago=240),
                    "spec": {
                        "secretName": "payments-tls",
                        "issuerRef": {"name": "letsencrypt-prod", "kind": "ClusterIssuer"},
                    },
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "notAfter": "2027-03-01T00:00:00Z",
                    },
                },
                {
                    "metadata": _meta("expiring-cert", minutes_ago=200),
                    "spec": {
                        "secretName": "expiring-tls",
                        "issuerRef": {"name": "letsencrypt-prod", "kind": "ClusterIssuer"},
                    },
                    "status": {
                        "conditions": [{"type": "Ready", "status": "False"}],
                        "notAfter": "2026-12-25T00:00:00Z",
                    },
                },
            ]
        },
        EXTERNAL_SECRETS_PATH: {
            "items": [
                {
                    "metadata": _meta("db-creds", minutes_ago=150),
                    "spec": {
                        "refreshInterval": "1h",
                        "secretStoreRef": {"name": "vault-prod", "kind": "ClusterSecretStore"},
                        "target": {"name": "db-creds"},
                    },
                    "status": {
                        "conditions": [
                            {"type": "Ready", "status": "True", "reason": "SecretSynced"}
                        ]
                    },
                }
            ]
        },
        INGRESSROUTES_PATH: {
            "items": [
                {
                    "metadata": _meta("api-route", minutes_ago=110),
                    "spec": {
                        "entryPoints": ["websecure"],
                        "routes": [
                            {
                                "match": "Host(`api.example.com`)",
                                "kind": "Rule",
                                "middlewares": [{"name": "rate-limit"}],
                                "services": [{"name": "checkout-svc", "port": 8080}],
                            }
                        ],
                        "tls": {},
                    },
                }
            ]
        },
        HTTPROUTES_PATH: {
            "items": [
                {
                    "metadata": _meta("public-http", minutes_ago=100),
                    "spec": {
                        "hostnames": ["shop.example.com"],
                        "parentRefs": [{"name": "edge-gw"}],
                        "rules": [{"backendRefs": [{"name": "checkout-svc", "port": 8080}]}],
                    },
                }
            ]
        },
        SERVICEMONITORS_PATH: {
            "items": [
                {
                    "metadata": _meta("api-metrics", minutes_ago=80),
                    "spec": {
                        "endpoints": [{"port": "metrics"}],
                        "selector": {"matchLabels": {"app": "storefront"}},
                    },
                }
            ]
        },
        SCALEDOBJECTS_PATH: {
            "items": [
                {
                    "metadata": _meta("worker-scaler", minutes_ago=70),
                    "spec": {
                        "scaleTargetRef": {"kind": "Deployment", "name": "worker-deploy"},
                        "minReplicaCount": 1,
                        "maxReplicaCount": 10,
                        "triggers": [{"type": "kafka"}],
                    },
                    "status": {
                        "conditions": [
                            {"type": "Ready", "status": "True"},
                            {"type": "Active", "status": "True"},
                        ]
                    },
                }
            ]
        },
        WIDGETS_PATH: {
            "items": [
                {
                    "metadata": _meta("alpha-widget", minutes_ago=30),
                    "spec": {"tier": "gold", "replicas": 3},
                    "status": {"phase": "Active"},
                }
            ]
        },
    }


def _pod_payload(name: str, *, labels: dict[str, str] | None = None) -> dict[str, Any]:
    metadata = _meta(name, minutes_ago=25)
    if labels is not None:
        metadata["labels"] = labels
    return {
        "metadata": metadata,
        "spec": {"nodeName": "node-1", "containers": [{"name": "main", "image": "app:latest"}]},
        "status": {
            "phase": "Running",
            "podIP": "10.244.0.10",
            "containerStatuses": [{"name": "main", "ready": True, "restartCount": 0}],
        },
    }


class _CrdFakeCluster:
    """In-process fake Kubernetes API server for real-terminal CRD TUI tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.routes = _build_routes()
        self.patches: list[tuple[str, dict[str, Any]]] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        host, port = self._server.server_address[:2]
        self.url = f"http://{host}:{port}"

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def recorded_patches(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            return list(self.patches)

    def _record_patch(self, path: str, body: dict[str, Any]) -> None:
        with self._lock:
            self.patches.append((path, body))

    def _handle_get(self, path: str, query: dict[str, list[str]]) -> tuple[int, str, bytes]:
        if query.get("watch") == ["true"]:
            return 404, "application/json", json.dumps(_status_404("watch disabled")).encode()
        if path == f"/api/v1/namespaces/{NAMESPACE}/pods":
            selector = query.get("labelSelector", [""])[0]
            if "workflows.argoproj.io/workflow=etl-daily" in selector:
                pod = _pod_payload(
                    "etl-daily-pod-1", labels={"workflows.argoproj.io/workflow": "etl-daily"}
                )
            else:
                pod = _pod_payload("storefront-7d9f", labels={"app": "storefront"})
            return 200, "application/json", json.dumps({"items": [pod]}).encode()
        if path == f"/api/v1/namespaces/{NAMESPACE}/pods/etl-daily-pod-1/log":
            if query.get("follow") == ["true"]:
                return 200, "text/plain", b""
            log_text = 'step 1 complete\n{"level":"info","msg":"etl finished"}\n'
            return 200, "text/plain", log_text.encode()
        if path in {
            ROLLOUTS_PATH,
            f"/apis/metrics.k8s.io/v1beta1/namespaces/{NAMESPACE}/pods",
        }:
            return 404, "application/json", json.dumps(_status_404("not found")).encode()
        payload = self.routes.get(path)
        if payload is not None:
            return 200, "application/json", json.dumps(payload).encode()
        return 404, "application/json", json.dumps(_status_404(f"unknown path: {path}")).encode()

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        cluster = self

        class _Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, content_type: str, body: bytes) -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                with suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(body)

            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                code, content_type, body = cluster._handle_get(parts.path, parse_qs(parts.query))
                self._send(code, content_type, body)

            def do_PATCH(self) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                body = payload if isinstance(payload, dict) else {}
                cluster._record_patch(parts.path, body)
                response = {"kind": "Status", "status": "Success", "metadata": {"name": "ok"}}
                self._send(200, "application/json", json.dumps(response).encode())

            @override
            def log_message(self, format: str, *args: object) -> None:
                del format, args

        return _Handler


def _write_kubeconfig(path: Path, server_url: str) -> None:
    content = "\n".join(
        [
            "apiVersion: v1",
            "kind: Config",
            f"current-context: {CONTEXT_NAME}",
            "clusters:",
            f"  - name: {CONTEXT_NAME}",
            "    cluster:",
            f"      server: {server_url}",
            "      insecure-skip-tls-verify: true",
            "users:",
            "  - name: demo-user",
            "    user:",
            "      token: fake-token",
            "contexts:",
            f"  - name: {CONTEXT_NAME}",
            "    context:",
            f"      cluster: {CONTEXT_NAME}",
            "      user: demo-user",
            f"      namespace: {NAMESPACE}",
            "",
        ]
    )
    path.write_text(content, encoding="utf-8")


def _require_tu_and_extras() -> None:
    if shutil.which("tu") is None:
        if os.environ.get("KUNO_REQUIRE_TU") == "1":
            pytest.fail("terminal-use (tu) is not installed")
        pytest.skip("terminal-use (tu) is not installed")

    installed = {ep.name for ep in entry_points(group=ENTRY_POINT_GROUP)}
    missing = sorted(EXPECTED_ENTRY_POINTS - installed)
    if missing:
        msg = f"official kuno extras not installed: {', '.join(missing)}"
        if os.environ.get("KUNO_REQUIRE_EXTRAS") == "1":
            pytest.fail(msg)
        pytest.skip("official kuno extras not installed")


def _run_tu(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["tu", *args],  # noqa: S607
        check=check,
        capture_output=True,
        text=True,
    )


def _list_sessions() -> list[dict[str, Any]]:
    proc = _run_tu("list", "--json", check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    parsed: object = json.loads(proc.stdout)
    return parsed if isinstance(parsed, list) else []


class _CrdTuSession:
    """Thin wrapper around a live `tu` session connected to `_CrdFakeCluster`."""

    def __init__(self, name: str, cluster: _CrdFakeCluster) -> None:
        self.name = name
        self.cluster = cluster

    def press(self, *keys: str) -> None:
        _run_tu("press", "--name", self.name, *keys)

    def type_text(self, text: str) -> None:
        _run_tu("type", "--name", self.name, text)

    def screenshot_text(self) -> str:
        proc = _run_tu("screenshot", "--name", self.name, "--json")
        data: object = json.loads(proc.stdout)
        if isinstance(data, dict):
            content = data.get("content", "")
            return content if isinstance(content, str) else ""
        return ""

    def screenshot_png(self, output: Path) -> None:
        _run_tu("screenshot", "--name", self.name, "--png", "--no-cursor", "-o", str(output))

    def wait_text(self, pattern: str, *, timeout_ms: int = 10_000) -> str:
        proc = _run_tu(
            "wait",
            "--name",
            self.name,
            "--text",
            pattern,
            "--timeout",
            str(timeout_ms),
            check=False,
        )
        screen = self.screenshot_text()
        if proc.returncode != 0:
            raise AssertionError(
                f"Timed out waiting for {pattern!r} after {timeout_ms}ms.\n"
                f"stderr={proc.stderr!r}\nScreen:\n{screen}"
            )
        return screen

    def wait_absent(self, pattern: str, *, timeout_ms: int = 8_000) -> str:
        regex = re.compile(pattern)
        deadline = time.monotonic() + (timeout_ms / 1000)
        screen = ""
        while time.monotonic() < deadline:
            screen = self.screenshot_text()
            if regex.search(screen) is None:
                return screen
            time.sleep(0.05)
        raise AssertionError(
            f"Timed out waiting for {pattern!r} to disappear after {timeout_ms}ms.\n"
            f"Screen:\n{screen}"
        )


def _wait_for_patch(
    cluster: _CrdFakeCluster,
    predicate: Any,
    description: str,
    *,
    timeout_s: float = 8.0,
) -> tuple[str, dict[str, Any]]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for path, body in cluster.recorded_patches():
            if predicate(path, body):
                return path, body
        time.sleep(0.05)
    raise AssertionError(
        f"Timed out waiting for patch ({description}). Recorded: {cluster.recorded_patches()!r}"
    )


def run_command(session: _CrdTuSession, command: str) -> None:
    """Open the command bar, type ``command``, submit it, and wait for the bar to close."""
    cmd = command.lstrip(":")
    session.press(":")
    session.wait_text(r"│:│.*command")
    session.type_text(cmd)
    session.wait_text(r"│:│.*" + re.escape(cmd))
    session.press("Enter")
    session.wait_absent(r"│:│")


@contextmanager
def open_crd_session() -> Generator[_CrdTuSession]:
    """Launch `kuno` inside a real `tu` PTY backed by an isolated `_CrdFakeCluster`."""
    _require_tu_and_extras()
    cluster = _CrdFakeCluster()
    cluster.start()
    session_name = f"kuno-crd-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        with tempfile.TemporaryDirectory(prefix="kuno-crd-tui-") as tmp:
            tmp_dir = Path(tmp)
            kubeconfig = tmp_dir / "kubeconfig"
            home_dir = tmp_dir / "home"
            cache_dir = tmp_dir / "cache"
            home_dir.mkdir()
            cache_dir.mkdir()
            _write_kubeconfig(kubeconfig, cluster.url)
            _run_tu(
                "run",
                "--name",
                session_name,
                "--size",
                TERMINAL_SIZE,
                "--cwd",
                str(REPO_ROOT),
                "--env",
                f"KUBECONFIG={kubeconfig}",
                "--env",
                f"HOME={home_dir}",
                "--env",
                f"XDG_CACHE_HOME={cache_dir}",
                "--",
                sys.executable,
                "-m",
                "kuno",
                "-c",
                CONTEXT_NAME,
                "-n",
                NAMESPACE,
            )
            session = _CrdTuSession(session_name, cluster)
            session.wait_text("storefront-7d9f", timeout_ms=15_000)
            yield session
    finally:
        _run_tu("kill", "--name", session_name, check=False)
        cluster.close()
        active_names = [entry.get("name") for entry in _list_sessions()]
        assert session_name not in active_names, f"tu session leaked: {session_name}"


def test_crd_tui_crds_browser_generic_and_extra_precedence() -> None:
    with open_crd_session() as session:
        run_command(session, ":crds")
        screen = session.wait_text("applications.argoproj.io")
        for expected in (
            "widgets.example.io",
            "argoproj.io",
            "example.io",
            "v1alpha1",
            "Application",
            "Widget",
            "Namespaced",
        ):
            assert expected in screen, f"missing {expected!r} in CRDs view:\n{screen}"

        session.press("Enter")
        screen = session.wait_text("payments-app")
        for expected in (
            "Applications",
            "Synced",
            "Healthy",
            "billing-app",
            "OutOfSync",
            "Degraded",
            "Revision",
            "Age",
            "main",
            "v2.1.0",
            "github.com/org/",
        ):
            assert expected in screen, f"missing {expected!r} in Applications view:\n{screen}"
        assert "▍" not in screen, f"unexpected horizontal overflow in Applications view:\n{screen}"

        session.press("Backspace")
        session.wait_text("applications.argoproj.io")
        session.press("j", "Enter")
        screen = session.wait_text("alpha-widget")
        for expected in ("Widget", "Active", "gold", "3"):
            assert expected in screen, f"missing {expected!r} in generic Widget view:\n{screen}"


def test_crd_tui_argocd_actions_and_missing_crd_404() -> None:
    with open_crd_session() as session:
        run_command(session, ":apps")
        screen = session.wait_text("payments-app")
        assert "billing-app" in screen

        session.press("s")
        session.wait_text("Sync Application")
        session.press("y")
        session.wait_absent("Sync Application")

        _sync_path, sync_body = _wait_for_patch(
            session.cluster,
            lambda path, body: (
                path.startswith(f"{APPS_PATH}/")
                and isinstance(body.get("operation"), dict)
                and body["operation"].get("sync", {}).get("prune") is False
            ),
            "Argo CD sync patch with prune=False",
        )
        assert sync_body["operation"]["sync"]["prune"] is False

        session.press("R")
        _wait_for_patch(
            session.cluster,
            lambda path, body: (
                path.startswith(f"{APPS_PATH}/")
                and body.get("metadata", {})
                .get("annotations", {})
                .get("argocd.argoproj.io/refresh")
                == "hard"
            ),
            "Argo CD hard refresh annotation patch",
        )

        run_command(session, ":rollouts")
        session.wait_text("CRD not installed in this cluster")


def test_crd_tui_drilldowns_and_extra_views() -> None:
    with open_crd_session() as session:
        run_command(session, ":certs")
        screen = session.wait_text("payments-tls")
        for expected in ("expiring-cert", "Not After", "Age", "2027-03-01", "2026-12-25"):
            assert expected in screen, f"missing {expected!r} in Certificates view:\n{screen}"
        assert "▍" not in screen, f"unexpected horizontal overflow in Certificates view:\n{screen}"
        session.press("Enter")
        session.wait_text(r"╭─ Secrets ─")
        session.press("i")
        info_screen = session.wait_text("Secret Info")
        assert "secret/payments-tls" in info_screen
        session.press("i")
        session.wait_absent("Secret Info")

        run_command(session, ":es")
        es_screen = session.wait_text("SecretSynced")
        for expected in ("db-creds", "Refresh", "Age", "1h"):
            assert expected in es_screen, (
                f"missing {expected!r} in ExternalSecrets view:\n{es_screen}"
            )
        assert "▍" not in es_screen, (
            f"unexpected horizontal overflow in ExternalSecrets view:\n{es_screen}"
        )
        session.press("R")
        _wait_for_patch(
            session.cluster,
            lambda path, body: (
                path.startswith(f"{EXTERNAL_SECRETS_PATH}/")
                and "force-sync" in body.get("metadata", {}).get("annotations", {})
            ),
            "ExternalSecret force-sync annotation patch",
        )
        session.wait_text("Force-synced externalsecret/db-creds")
        session.press("Enter")
        session.wait_text(r"╭─ Secrets ─")
        session.press("i")
        info_screen = session.wait_text("Secret Info")
        assert re.search(r"(?<!external)secret/db-creds", info_screen) is not None
        session.press("i")
        session.wait_absent("Secret Info")

        run_command(session, ":wf")
        wf_screen = session.wait_text("etl-daily")
        assert "Running" in wf_screen
        assert "3/5" in wf_screen
        session.press("Enter")
        session.wait_text("Logs — workflow/etl-daily")
        log_screen = session.wait_text(r"etl finished|step 1 complete")
        assert "Logs — workflow/etl-daily" in log_screen
        session.press("Escape")
        session.wait_text(r"╭─ Workflows ─")

        run_command(session, ":ir")
        session.wait_text("api-route")
        session.press("Enter")
        session.wait_text(r"╭─ Services ─")
        session.wait_text("checkout-svc")

        run_command(session, ":httproutes")
        session.wait_text("public-http")

        run_command(session, ":sm")
        session.wait_text("api-metrics")

        run_command(session, ":so")
        session.wait_text("worker-scaler")
        session.press("Enter")
        session.wait_text(r"╭─ Deployments ─")
        session.wait_text("worker-deploy")
