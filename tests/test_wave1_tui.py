"""Self-contained real-terminal tests for Wave 1 (v0.4) TUI features."""

from __future__ import annotations

import base64
import gzip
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
OTHER_NAMESPACE = "payments"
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
        "helm",
    }
)
PODS_NS_PATH = f"/api/v1/namespaces/{NAMESPACE}/pods"
PODS_ALL_PATH = "/api/v1/pods"
STOREFRONT_LOG_PATH = f"{PODS_NS_PATH}/storefront-web-1/log"
CONFIGMAPS_NS_PATH = f"/api/v1/namespaces/{NAMESPACE}/configmaps"
SECRETS_NS_PATH = f"/api/v1/namespaces/{NAMESPACE}/secrets"
SECRET_PLAIN_VALUE = "super-secret-value-42"  # noqa: S105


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


def _meta(
    name: str,
    *,
    namespace: str | None = NAMESPACE,
    minutes_ago: int = 15,
    labels: dict[str, str] | None = None,
    managed_fields: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "name": name,
        "uid": f"uid-{name}",
        "creationTimestamp": _iso_ago(minutes_ago),
    }
    if namespace is not None:
        metadata["namespace"] = namespace
    if labels is not None:
        metadata["labels"] = labels
    if managed_fields is not None:
        metadata["managedFields"] = managed_fields
    return metadata


def _pod_payload(
    name: str,
    *,
    namespace: str = NAMESPACE,
    container: str,
    labels: dict[str, str],
    init_containers: list[dict[str, str]] | None = None,
    managed_fields: list[dict[str, Any]] | None = None,
    minutes_ago: int = 25,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "nodeName": "node-1",
        "containers": [{"name": container, "image": "app:latest"}],
    }
    status: dict[str, Any] = {
        "phase": "Running",
        "podIP": "10.244.0.10",
        "containerStatuses": [{"name": container, "ready": True, "restartCount": 0}],
    }
    if init_containers is not None:
        spec["initContainers"] = init_containers
        status["initContainerStatuses"] = [
            {"name": item["name"], "ready": True, "restartCount": 0} for item in init_containers
        ]
    return {
        "metadata": _meta(
            name,
            namespace=namespace,
            minutes_ago=minutes_ago,
            labels=labels,
            managed_fields=managed_fields,
        ),
        "spec": spec,
        "status": status,
    }


def _helm_release_secret(
    name: str,
    *,
    version: int,
    status: str,
    minutes_ago: int,
) -> dict[str, Any]:
    release = {
        "name": name,
        "version": version,
        "namespace": NAMESPACE,
        "info": {
            "status": status,
            "last_deployed": _iso_ago(minutes_ago),
            "notes": "Visit http://storefront.local",
        },
        "chart": {
            "metadata": {
                "name": "storefront",
                "version": "1.4.0",
                "appVersion": "2.3.1",
            }
        },
        "config": {"replicaCount": 3},
        "manifest": "kind: Service\nmetadata:\n  name: storefront\n",
    }
    compressed = gzip.compress(json.dumps(release).encode("utf-8"))
    encoded = base64.b64encode(base64.b64encode(compressed)).decode("ascii")
    return {
        "metadata": _meta(
            f"sh.helm.release.v1.{name}.v{version}",
            minutes_ago=minutes_ago,
            labels={
                "owner": "helm",
                "name": name,
                "version": str(version),
                "status": status,
            },
        ),
        "type": "helm.sh/release.v1",
        "data": {"release": encoded},
    }


def _build_fixtures() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    storefront_web = _pod_payload(
        "storefront-web-1",
        namespace=NAMESPACE,
        container="web",
        labels={"app": "storefront"},
        init_containers=[{"name": "init-db", "image": "busybox"}],
        managed_fields=[{"manager": "kubectl"}],
        minutes_ago=40,
    )
    worker_batch = _pod_payload(
        "worker-batch-1",
        namespace=NAMESPACE,
        container="worker",
        labels={"app": "worker"},
        minutes_ago=30,
    )
    payments_api = _pod_payload(
        "payments-api-1",
        namespace=OTHER_NAMESPACE,
        container="api",
        labels={"app": "payments"},
        minutes_ago=20,
    )
    secret_b64 = base64.b64encode(SECRET_PLAIN_VALUE.encode("utf-8")).decode("ascii")
    routes: dict[str, dict[str, Any]] = {
        "/api/v1/namespaces": {
            "items": [
                {"metadata": _meta("default", namespace=None, minutes_ago=600)},
                {"metadata": _meta(NAMESPACE, namespace=None, minutes_ago=300)},
                {"metadata": _meta(OTHER_NAMESPACE, namespace=None, minutes_ago=300)},
            ]
        },
        PODS_NS_PATH: {"items": [storefront_web, worker_batch]},
        PODS_ALL_PATH: {"items": [storefront_web, worker_batch, payments_api]},
        CONFIGMAPS_NS_PATH: {
            "items": [
                {
                    "metadata": _meta("app-config", minutes_ago=90),
                    "data": {"LOG_LEVEL": "info", "FEATURE_FLAG": "enabled"},
                }
            ]
        },
        SECRETS_NS_PATH: {
            "items": [
                {
                    "metadata": _meta(
                        "api-creds",
                        minutes_ago=80,
                        managed_fields=[{"manager": "helm"}],
                    ),
                    "type": "Opaque",
                    "data": {"API_TOKEN": secret_b64},
                }
            ]
        },
    }
    helm_secrets = {
        "items": [
            _helm_release_secret("storefront", version=1, status="superseded", minutes_ago=120),
            _helm_release_secret("storefront", version=2, status="deployed", minutes_ago=15),
        ]
    }
    return routes, helm_secrets


class _Wave1FakeCluster:
    """In-process fake Kubernetes API server for real-terminal Wave 1 TUI tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.routes, self.helm_secrets = _build_fixtures()
        self.deletes: list[str] = []
        self.log_queries: list[tuple[str, str]] = []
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

    def recorded_deletes(self) -> list[str]:
        with self._lock:
            return list(self.deletes)

    def recorded_log_queries(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self.log_queries)

    def _record_delete(self, path: str) -> None:
        with self._lock:
            self.deletes.append(path)

    def _record_log_query(self, container: str, previous: str) -> None:
        with self._lock:
            self.log_queries.append((container, previous))

    def _handle_get(self, path: str, query: dict[str, list[str]]) -> tuple[int, str, bytes]:
        if query.get("watch") == ["true"]:
            return 404, "application/json", json.dumps(_status_404("watch disabled")).encode()
        if path.startswith("/apis/metrics.k8s.io/"):
            return 404, "application/json", json.dumps(_status_404("metrics unavailable")).encode()
        if path == STOREFRONT_LOG_PATH:
            if query.get("follow") == ["true"]:
                return 200, "text/plain", b""
            container = query.get("container", [""])[0]
            previous = query.get("previous", [""])[0]
            self._record_log_query(container, previous)
            if previous == "true":
                body = "previous crash log\n"
            elif container == "init-db":
                body = "init-db completed\n"
            else:
                body = "serving traffic\n"
            return 200, "text/plain", body.encode()
        if path == SECRETS_NS_PATH:
            selector = query.get("labelSelector", [""])[0]
            if "owner=helm" in selector:
                return 200, "application/json", json.dumps(self.helm_secrets).encode()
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

            def do_DELETE(self) -> None:
                parts = urlsplit(self.path)
                cluster._record_delete(parts.path)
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


class _Wave1TuSession:
    """Thin wrapper around a live `tu` session connected to `_Wave1FakeCluster`."""

    def __init__(self, name: str, cluster: _Wave1FakeCluster) -> None:
        self.name = name
        self.cluster = cluster

    def press(self, *keys: str) -> None:
        _run_tu("press", "--name", self.name, *keys)

    def type_text(self, text: str) -> None:
        _run_tu("type", "--name", self.name, "--", text)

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


def run_command(session: _Wave1TuSession, command: str) -> None:
    """Open the command bar, type ``command``, submit it, and wait for the bar to close."""
    cmd = command.lstrip(":")
    session.press(":")
    session.wait_text(r"│:│.*command")
    session.type_text(cmd)
    session.wait_text(r"│:│.*" + re.escape(cmd))
    session.press("Enter")
    session.wait_absent(r"│:│")


def apply_filter(session: _Wave1TuSession, query: str) -> None:
    """Open the filter bar, type ``query``, submit it, and return focus to the table."""
    session.press("/")
    session.wait_text(r"│/│")
    session.type_text(query)
    session.wait_text(r"│/│.*" + re.escape(query))
    session.press("Enter")
    session.wait_absent(r"│/│")


@contextmanager
def open_wave1_session(*, extra_args: tuple[str, ...] = ()) -> Generator[_Wave1TuSession]:
    """Launch `kuno` inside a real `tu` PTY backed by an isolated `_Wave1FakeCluster`."""
    _require_tu_and_extras()
    cluster = _Wave1FakeCluster()
    cluster.start()
    session_name = f"kuno-wave1-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        with tempfile.TemporaryDirectory(prefix="kuno-wave1-tui-") as tmp:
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
                *extra_args,
            )
            session = _Wave1TuSession(session_name, cluster)
            session.wait_text("storefront-web-1", timeout_ms=15_000)
            yield session
    finally:
        _run_tu("kill", "--name", session_name, check=False)
        cluster.close()
        active_names = [entry.get("name") for entry in _list_sessions()]
        assert session_name not in active_names, f"tu session leaked: {session_name}"


def test_wave1_tui_filter_and_all_namespaces() -> None:
    with open_wave1_session() as session:
        screen = session.wait_text("worker-batch-1")
        assert "storefront-web-1" in screen

        apply_filter(session, "storefront")
        screen = session.wait_absent("worker-batch-1")
        assert "storefront-web-1" in screen
        assert "1/2" in screen

        session.press("Escape")
        screen = session.wait_text("worker-batch-1")
        assert "storefront-web-1" in screen

        apply_filter(session, "!storefront")
        screen = session.wait_absent("storefront-web-1")
        assert "worker-batch-1" in screen

        session.press("Escape")
        session.wait_text("storefront-web-1")

        apply_filter(session, "-l app=storefront")
        screen = session.wait_absent("worker-batch-1")
        assert "storefront-web-1" in screen

        session.press("Escape")
        session.wait_text("worker-batch-1")

        session.press("0")
        screen = session.wait_text("payments-api-1")
        for expected in ("ns: all", "Namespace", "payments-api-1", OTHER_NAMESPACE, NAMESPACE):
            assert expected in screen, f"missing {expected!r} in all-ns view:\n{screen}"
        assert "▍" not in screen, f"unexpected horizontal overflow in all-ns view:\n{screen}"


def test_wave1_tui_configmaps_secret_decode_and_clean_yaml() -> None:
    with open_wave1_session() as session:
        run_command(session, ":cm")
        session.wait_text("app-config")
        session.press("x")
        cm_screen = session.wait_text("LOG_LEVEL")
        assert "enabled" in cm_screen
        session.press("Escape")
        session.wait_text(r"╭─ ConfigMaps ─")

        run_command(session, ":secrets")
        session.wait_text("api-creds")
        session.press("x")
        secret_screen = session.wait_text("API_TOKEN")
        assert "••••••••" in secret_screen
        assert SECRET_PLAIN_VALUE not in secret_screen
        session.press("v")
        revealed_screen = session.wait_text(SECRET_PLAIN_VALUE)
        assert SECRET_PLAIN_VALUE in revealed_screen
        session.press("Escape")
        session.wait_text(r"╭─ Secrets ─")

        session.press("y")
        clean_yaml = session.wait_text("YAML — api-creds")
        assert "managedFields" not in clean_yaml
        session.press("m")
        full_yaml = session.wait_text("managedFields")
        assert "managedFields" in full_yaml


def test_wave1_tui_readonly_helm_and_previous_logs() -> None:
    with open_wave1_session(extra_args=("--readonly",)) as ro_session:
        ro_screen = ro_session.screenshot_text()
        assert "[RO]" in ro_screen, f"missing [RO] badge in status line:\n{ro_screen}"
        ro_session.press("ctrl+d")
        ro_session.wait_text("Read-only mode")
        assert ro_session.cluster.recorded_deletes() == []

    with open_wave1_session() as session:
        run_command(session, ":helm")
        helm_screen = session.wait_text("storefront-1.4.0")
        for expected in ("Helm Releases", "storefront", "deployed", "storefront-1.4.0", "2.3.1"):
            assert expected in helm_screen, f"missing {expected!r} in Helm Releases:\n{helm_screen}"
        assert "▍" not in helm_screen, (
            f"unexpected horizontal overflow in Helm Releases:\n{helm_screen}"
        )

        session.press("v")
        values_screen = session.wait_text("replicaCount: 3")
        assert "Values — storefront" in values_screen
        session.press("Escape")
        session.wait_text("Helm Releases")

        session.press("Enter")
        rev_screen = session.wait_text("storefront.v2")
        for expected in ("Helm Revisions", "storefront.v2", "storefront.v1"):
            assert expected in rev_screen, f"missing {expected!r} in Helm Revisions:\n{rev_screen}"
        assert "▍" not in rev_screen, (
            f"unexpected horizontal overflow in Helm Revisions:\n{rev_screen}"
        )

        run_command(session, ":pods")
        session.wait_text("storefront-web-1")
        session.press("l")
        session.wait_text("serving traffic")
        session.press("p")
        prev_screen = session.wait_text("previous crash log")
        assert "PREV|" in prev_screen, f"missing PREV| in logs status:\n{prev_screen}"
        assert "(previous)" in prev_screen, f"missing (previous) in logs title:\n{prev_screen}"
        assert any(prev == "true" for _, prev in session.cluster.recorded_log_queries()), (
            f"expected previous=true query, got {session.cluster.recorded_log_queries()!r}"
        )
        session.press("ctrl+l")
        init_screen = session.wait_text(r"\(init\)")
        assert "(init)" in init_screen
