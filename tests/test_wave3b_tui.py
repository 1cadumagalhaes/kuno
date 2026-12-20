"""Self-contained real-terminal tests for Wave 3B views, favorites, overview and events.

Every test drives ``kuno`` inside a real ``tu`` PTY backed by an in-process fake
Kubernetes API server, so the assertions run against the rendered screen rather
than against widget state.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import pytest
from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import Generator

pytestmark = pytest.mark.terminal

JsonObject = dict[str, Any]

REPO_ROOT = Path(__file__).resolve().parent.parent
NAMESPACE = "storefront"
CONTEXT_NAME = "demo-cluster"
SECOND_CONTEXT_NAME = "staging-cluster"
TERMINAL_SIZE = "118x36"

CORE_API = "/api/v1"
APPS_API = "/apis/apps/v1"
METRICS_API = "/apis/metrics.k8s.io/v1beta1"

NAMESPACES_PATH = f"{CORE_API}/namespaces"
NODES_PATH = f"{CORE_API}/nodes"
PODS_NS_PATH = f"{CORE_API}/namespaces/{NAMESPACE}/pods"
PODS_ALL_PATH = f"{CORE_API}/pods"
DEPLOYMENTS_NS_PATH = f"{APPS_API}/namespaces/{NAMESPACE}/deployments"
EVENTS_NS_PATH = f"{CORE_API}/namespaces/{NAMESPACE}/events"
EVENTS_ALL_PATH = f"{CORE_API}/events"
NODE_METRICS_PATH = f"{METRICS_API}/nodes"
POD_METRICS_NS_PATH = f"{METRICS_API}/namespaces/{NAMESPACE}/pods"
POD_METRICS_ALL_PATH = f"{METRICS_API}/pods"

EVENTS_RESOURCE_VERSION = "77"
WATCH_HEAD_START_SECONDS = 0.15
WATCH_HOLD_SECONDS = 15.0
COMMAND_BAR_MARKER = "\u2502:\u2502"
STATUS_LINE_MARKER = "\u2b22 kuno"
OVERFLOW_MARKER = "\u258d"
FAVORITE_MARKER = "\u2605"
SEEDED_CONFIG = '[aliases]\ndp = "deployments"\nov = "overview"\n'
LOAD_TIMEOUT_MS = 20_000


def _iso_ago(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _status_404(message: str) -> JsonObject:
    return {
        "kind": "Status",
        "apiVersion": "v1",
        "status": "Failure",
        "message": message,
        "reason": "NotFound",
        "code": 404,
    }


def _meta(name: str, *, namespace: str | None = NAMESPACE, minutes_ago: int = 15) -> JsonObject:
    metadata: JsonObject = {
        "name": name,
        "uid": f"uid-{name}",
        "creationTimestamp": _iso_ago(minutes_ago),
    }
    if namespace is not None:
        metadata["namespace"] = namespace
    return metadata


def _namespace(name: str) -> JsonObject:
    return {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": _meta(name, namespace=None, minutes_ago=300),
        "status": {"phase": "Active"},
    }


def _node(name: str) -> JsonObject:
    capacity: JsonObject = {"cpu": "4", "memory": "8Gi"}
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": _meta(name, namespace=None, minutes_ago=600),
        "spec": {},
        "status": {
            "capacity": dict(capacity),
            "allocatable": dict(capacity),
            "conditions": [{"type": "Ready", "status": "True"}],
            "nodeInfo": {"kubeletVersion": "v1.31.0"},
            "addresses": [{"type": "InternalIP", "address": "10.244.0.5"}],
        },
    }


def _node_metric(name: str, *, cpu: str, memory: str) -> JsonObject:
    return {
        "metadata": _meta(name, namespace=None),
        "timestamp": _iso_ago(0),
        "window": "30s",
        "usage": {"cpu": cpu, "memory": memory},
    }


def _pod(
    name: str,
    *,
    limits: JsonObject | None,
    requests: JsonObject,
    node: str = "worker-alpha",
) -> JsonObject:
    resources: JsonObject = {"requests": dict(requests)}
    if limits is not None:
        resources["limits"] = dict(limits)
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": _meta(name, minutes_ago=20),
        "spec": {
            "nodeName": node,
            "containers": [
                {"name": "app", "image": "app:latest", "resources": resources},
            ],
        },
        "status": {
            "phase": "Running",
            "podIP": "10.244.0.21",
            "qosClass": "Burstable",
            "containerStatuses": [{"name": "app", "ready": True, "restartCount": 0}],
        },
    }


def _pod_metric(name: str, *, cpu: str, memory: str) -> JsonObject:
    return {
        "metadata": _meta(name),
        "timestamp": _iso_ago(0),
        "window": "30s",
        "containers": [{"name": "app", "usage": {"cpu": cpu, "memory": memory}}],
    }


def _deployment(name: str, *, replicas: int) -> JsonObject:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": _meta(name, minutes_ago=60),
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": {"app": name}},
                "spec": {"containers": [{"name": "api", "image": "checkout:1.4"}]},
            },
        },
        "status": {
            "replicas": replicas,
            "readyReplicas": replicas,
            "updatedReplicas": replicas,
            "availableReplicas": replicas,
        },
    }


def _event(
    name: str,
    *,
    event_type: str,
    reason: str,
    message: str,
    count: int,
    object_name: str,
    minutes_ago: int = 5,
) -> JsonObject:
    stamp = _iso_ago(minutes_ago)
    return {
        "apiVersion": "v1",
        "kind": "Event",
        "metadata": _meta(name, minutes_ago=minutes_ago),
        "type": event_type,
        "reason": reason,
        "message": message,
        "count": count,
        "lastTimestamp": stamp,
        "eventTime": stamp,
        "involvedObject": {"kind": "Pod", "name": object_name, "namespace": NAMESPACE},
        "source": {"component": "kubelet"},
    }


def _build_collections() -> dict[str, tuple[list[JsonObject], JsonObject]]:
    """Every collection the fake API serves, keyed by request path."""
    pods = [
        _pod(
            "api-hot",
            limits={"cpu": "1", "memory": "1Gi"},
            requests={"cpu": "250m", "memory": "256Mi"},
        ),
        _pod(
            "worker-warn",
            limits={"cpu": "1", "memory": "1Gi"},
            requests={"cpu": "200m", "memory": "256Mi"},
            node="worker-hot",
        ),
        _pod("batch-req", limits=None, requests={"cpu": "500m", "memory": "512Mi"}),
    ]
    pod_metrics = [
        _pod_metric("api-hot", cpu="900m", memory="920Mi"),
        _pod_metric("worker-warn", cpu="750m", memory="512Mi"),
        _pod_metric("batch-req", cpu="200m", memory="256Mi"),
    ]
    events = [
        _event(
            "api-hot.1",
            event_type="Warning",
            reason="BackOff",
            message="Back-off restarting failed container",
            count=3,
            object_name="api-hot",
            minutes_ago=5,
        ),
        _event(
            "worker-warn.1",
            event_type="Normal",
            reason="Pulled",
            message="Successfully pulled image",
            count=1,
            object_name="worker-warn",
            minutes_ago=8,
        ),
    ]
    events_metadata: JsonObject = {"metadata": {"resourceVersion": EVENTS_RESOURCE_VERSION}}
    return {
        NAMESPACES_PATH: ([_namespace("payments"), _namespace(NAMESPACE)], {}),
        NODES_PATH: ([_node("worker-alpha"), _node("worker-hot")], {}),
        NODE_METRICS_PATH: (
            [
                _node_metric("worker-alpha", cpu="500m", memory="2Gi"),
                _node_metric("worker-hot", cpu="3600m", memory="7Gi"),
            ],
            {},
        ),
        PODS_NS_PATH: (pods, {}),
        PODS_ALL_PATH: (pods, {}),
        POD_METRICS_NS_PATH: (pod_metrics, {}),
        POD_METRICS_ALL_PATH: (pod_metrics, {}),
        DEPLOYMENTS_NS_PATH: ([_deployment("checkout-api", replicas=2)], {}),
        EVENTS_NS_PATH: (events, dict(events_metadata)),
        EVENTS_ALL_PATH: (events, dict(events_metadata)),
    }


class _Wave3bFakeCluster:
    """In-process fake Kubernetes API server for real-terminal Wave 3B TUI tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._collections = _build_collections()
        self._event_paths = frozenset({EVENTS_NS_PATH, EVENTS_ALL_PATH})
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        host, port = self._server.server_address[:2]
        self.url = f"http://{host}:{port}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Wake any held watch stream first, then shut the server down."""
        self._stop_event.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def live_event(self) -> JsonObject:
        """The single event the watch route streams once and then keeps holding."""
        return _event(
            "api-hot.live",
            event_type="Warning",
            reason="FailedScheduling",
            message="Live watch warning arrived",
            count=1,
            object_name="api-hot",
            minutes_ago=0,
        )

    def wait_for_stop(self, seconds: float) -> bool:
        """Block up to ``seconds``, returning early once ``stop`` was requested."""
        return self._stop_event.wait(seconds)

    def _collection_body(self, path: str) -> bytes | None:
        entry = self._collections.get(path)
        if entry is None:
            return None
        items, extra = entry
        with self._lock:
            payload: JsonObject = {"items": list(items)}
        payload.update(extra)
        return json.dumps(payload).encode()

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        cluster = self

        class _Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, content_type: str, body: bytes) -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                with suppress(BrokenPipeError, ConnectionResetError, OSError):
                    self.wfile.write(body)

            def _stream_watch(self) -> None:
                """Hold one NDJSON watch stream open so the `live` marker stays visible."""
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Connection", "close")
                self.end_headers()
                cluster.wait_for_stop(WATCH_HEAD_START_SECONDS)
                line = json.dumps({"type": "ADDED", "object": cluster.live_event()})
                with suppress(BrokenPipeError, ConnectionResetError, OSError):
                    self.wfile.write(f"{line}\n".encode())
                    self.wfile.flush()
                cluster.wait_for_stop(WATCH_HOLD_SECONDS)

            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                query = parse_qs(parts.query)
                if query.get("watch") == ["true"]:
                    if parts.path in cluster._event_paths:
                        self._stream_watch()
                    else:
                        self._send(
                            404,
                            "application/json",
                            json.dumps(_status_404("watch disabled")).encode(),
                        )
                    return
                body = cluster._collection_body(parts.path)
                if body is not None:
                    self._send(200, "application/json", body)
                    return
                self._send(
                    404,
                    "application/json",
                    json.dumps(_status_404(f"unknown path: {parts.path}")).encode(),
                )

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
            f"  - name: {SECOND_CONTEXT_NAME}",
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
            f"  - name: {SECOND_CONTEXT_NAME}",
            "    context:",
            f"      cluster: {SECOND_CONTEXT_NAME}",
            "      user: demo-user",
            f"      namespace: {NAMESPACE}",
            "",
        ]
    )
    path.write_text(content, encoding="utf-8")


def _require_tu() -> None:
    if shutil.which("tu") is None:
        if os.environ.get("KUNO_REQUIRE_TU") == "1":
            pytest.fail("terminal-use (tu) is not installed")
        pytest.skip("terminal-use (tu) is not installed")


def _run_tu(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["tu", *args],  # noqa: S607
        check=check,
        capture_output=True,
        text=True,
    )


def _list_sessions() -> list[JsonObject]:
    proc = _run_tu("list", "--json", check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    parsed: object = json.loads(proc.stdout)
    if not isinstance(parsed, list):
        return []
    return [entry for entry in parsed if isinstance(entry, dict)]


def _session_names() -> list[str]:
    names: list[str] = []
    for entry in _list_sessions():
        name = entry.get("name")
        if isinstance(name, str):
            names.append(name)
    return names


class _Wave3bTuSession:
    """Thin wrapper around a live `tu` session connected to `_Wave3bFakeCluster`."""

    def __init__(
        self,
        name: str,
        cluster: _Wave3bFakeCluster,
        *,
        kubeconfig: Path,
        config_path: Path,
    ) -> None:
        self.name = name
        self.cluster = cluster
        self.kubeconfig = kubeconfig
        self.config_path = config_path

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

    def screenshot_png(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        _run_tu("screenshot", "--name", self.name, "--png", "--no-cursor", "-o", str(path))

    def status(self) -> JsonObject:
        proc = _run_tu("status", "--name", self.name, "--json")
        data: object = json.loads(proc.stdout)
        return data if isinstance(data, dict) else {}

    def wait_for_texts(
        self,
        *texts: str,
        absent: tuple[str, ...] = (),
        timeout_ms: int = 10_000,
    ) -> str:
        """Poll the rendered screen until every text is present and every absent one gone."""
        deadline = time.monotonic() + (timeout_ms / 1000)
        screen = ""
        while time.monotonic() < deadline:
            screen = self.screenshot_text()
            if all(text in screen for text in texts) and all(text not in screen for text in absent):
                return screen
            time.sleep(0.05)
        missing = [text for text in texts if text not in screen]
        still_present = [text for text in absent if text in screen]
        raise AssertionError(
            f"Timed out waiting for {texts!r} after {timeout_ms}ms.\n"
            f"missing={missing!r} still_present={still_present!r}\nScreen:\n{screen}"
        )

    def wait_for_line(self, *parts: str, timeout_ms: int = 10_000) -> str:
        """Poll until one rendered line contains every part (e.g. the command bar + text)."""
        deadline = time.monotonic() + (timeout_ms / 1000)
        screen = ""
        while time.monotonic() < deadline:
            screen = self.screenshot_text()
            for line in screen.splitlines():
                if all(part in line for part in parts):
                    return screen
            time.sleep(0.05)
        raise AssertionError(
            f"Timed out waiting for one line containing {parts!r} after {timeout_ms}ms.\n"
            f"Screen:\n{screen}"
        )

    def wait_absent(self, text: str, *, timeout_ms: int = 10_000) -> str:
        deadline = time.monotonic() + (timeout_ms / 1000)
        screen = ""
        while time.monotonic() < deadline:
            screen = self.screenshot_text()
            if text not in screen:
                return screen
            time.sleep(0.05)
        raise AssertionError(
            f"Timed out waiting for {text!r} to disappear after {timeout_ms}ms.\nScreen:\n{screen}"
        )


def run_command(session: _Wave3bTuSession, command: str) -> None:
    """Open the command bar, type ``command``, submit it, and wait for the bar to close."""
    cmd = command.lstrip(":")
    session.press(":")
    session.wait_for_line(COMMAND_BAR_MARKER)
    session.type_text(cmd)
    session.wait_for_line(COMMAND_BAR_MARKER, cmd)
    session.press("Enter")
    session.wait_absent(COMMAND_BAR_MARKER)


def _assert_no_overflow(screen: str, where: str) -> None:
    assert OVERFLOW_MARKER not in screen, f"horizontal overflow in {where}:\n{screen}"


def _favorites(config_path: Path) -> JsonObject:
    """The ``[favorites]`` table the app persisted in its own ``config.toml``."""
    data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    favorites = data.get("favorites")
    assert isinstance(favorites, dict), f"no [favorites] table in {config_path}: {data!r}"
    return {str(key): value for key, value in favorites.items()}


@contextmanager
def open_wave3b_session(
    *,
    extra_args: tuple[str, ...] = (),
    config_toml: str | None = None,
) -> Generator[_Wave3bTuSession]:
    """Launch `kuno` in a real `tu` PTY backed by `_Wave3bFakeCluster`.

    ``HOME``/``XDG_CONFIG_HOME`` point at a per-session temp directory, so
    ``session.config_path`` is that session's own ``config.toml``: ``config_toml``
    seeds it before launch and the app rewrites it when it saves preferences.
    """
    _require_tu()
    cluster = _Wave3bFakeCluster()
    cluster.start()
    name_prefix = f"kuno-wave3b-{os.getpid()}-"
    session_name = f"{name_prefix}{uuid.uuid4().hex[:8]}"
    try:
        with tempfile.TemporaryDirectory(prefix="kuno-wave3b-tui-") as tmp:
            tmp_dir = Path(tmp)
            tmp_home = tmp_dir / "home"
            config_dir = tmp_home / ".config"
            cache_dir = tmp_dir / "cache"
            config_path = config_dir / "kuno" / "config.toml"
            kubeconfig = tmp_dir / "kubeconfig"
            tmp_home.mkdir()
            cache_dir.mkdir()
            config_path.parent.mkdir(parents=True)
            if config_toml is not None:
                config_path.write_text(config_toml, encoding="utf-8")
            _write_kubeconfig(kubeconfig, cluster.url)
            try:
                _run_tu(
                    "run",
                    "--name",
                    session_name,
                    "--size",
                    TERMINAL_SIZE,
                    "--cwd",
                    str(REPO_ROOT),
                    "--env",
                    f"HOME={tmp_home}",
                    "--env",
                    f"XDG_CONFIG_HOME={config_dir}",
                    "--env",
                    f"XDG_CACHE_HOME={cache_dir}",
                    "--env",
                    "KUBECONFIG=/nonexistent/kuno-missing-kubeconfig",
                    "--",
                    sys.executable,
                    "-m",
                    "kuno",
                    "--kubeconfig",
                    str(kubeconfig),
                    *extra_args,
                )
                session = _Wave3bTuSession(
                    session_name,
                    cluster,
                    kubeconfig=kubeconfig,
                    config_path=config_path,
                )
                session.wait_for_texts(STATUS_LINE_MARKER, timeout_ms=LOAD_TIMEOUT_MS)
                yield session
            finally:
                _run_tu("kill", "--name", session_name, check=False)
    finally:
        cluster.stop()
        leaked = [name for name in _session_names() if name.startswith(name_prefix)]
        assert not leaked, f"tu sessions leaked: {leaked}"


def test_wave3b_tui_cli_view_aliases_favorites_and_utilization() -> None:
    with open_wave3b_session(
        extra_args=("--view", "nodes"),
        config_toml=SEEDED_CONFIG,
    ) as session:
        nodes = session.wait_for_texts(
            "worker-alpha",
            "worker-hot",
            "500m/4 12%",
            "3600m/4 90%",
            "7Gi/8Gi 88%",
            timeout_ms=LOAD_TIMEOUT_MS,
        )
        _assert_no_overflow(nodes, "nodes view")

        run_command(session, ":dp")
        deployments = session.wait_for_texts(
            "checkout-api",
            absent=("worker-alpha", "3600m/4 90%"),
        )
        _assert_no_overflow(deployments, "deployments view opened through the dp alias")

        run_command(session, ":pods")
        pods = session.wait_for_texts(
            "api-hot",
            "900m/1 90%",
            "920Mi/1Gi 90%",
            "worker-warn",
            "750m/1 75%",
            "batch-req",
            "200m/500m",
        )
        _assert_no_overflow(pods, "pods view")

        run_command(session, ":namespaces")
        session.wait_for_texts("payments", NAMESPACE, absent=("api-hot",))
        session.press("j")
        session.press("f")
        pinned_namespace = session.wait_for_texts(f"{FAVORITE_MARKER} {NAMESPACE}")
        _assert_no_overflow(pinned_namespace, "namespaces view after pinning storefront")
        assert _favorites(session.config_path)["namespaces"] == [NAMESPACE]

        run_command(session, ":contexts")
        session.wait_for_texts(CONTEXT_NAME, SECOND_CONTEXT_NAME, absent=("payments",))
        session.press("j")
        session.press("f")
        pinned_context = session.wait_for_texts(f"{FAVORITE_MARKER} {SECOND_CONTEXT_NAME}")
        _assert_no_overflow(pinned_context, "contexts view after pinning staging-cluster")
        assert _favorites(session.config_path)["contexts"] == [SECOND_CONTEXT_NAME]


def test_wave3b_tui_overview_and_live_events_warnings() -> None:
    with open_wave3b_session() as session:
        session.wait_for_texts("api-hot", "worker-warn", timeout_ms=LOAD_TIMEOUT_MS)

        run_command(session, ":overview")
        overview = session.wait_for_texts(
            "Ready: 2/2",
            "CPU: 4100m/8 51%",
            "Mem: 9Gi/16Gi 56%",
            "Total:     3",
            "Running:   3",
            "Warnings: 1",
            "BackOff",
        )
        _assert_no_overflow(overview, "overview screen")

        session.press("e")
        warnings_only = session.wait_for_texts(
            f"Events \u2014 namespace/{NAMESPACE} [Warnings]",
            "\u00b7 live",
            "BackOff",
            "FailedScheduling",
            absent=("Pulled",),
        )
        _assert_no_overflow(warnings_only, "events screen (warnings only, live)")

        session.press("w")
        all_events = session.wait_for_texts(
            "Pulled",
            "BackOff",
            "FailedScheduling",
            absent=("[Warnings]",),
        )
        _assert_no_overflow(all_events, "events screen (warnings filter off)")

        session.press("w")
        warnings_again = session.wait_for_texts("[Warnings]", "BackOff", absent=("Pulled",))
        _assert_no_overflow(warnings_again, "events screen (warnings filter back on)")

        session.press("Escape")
        explorer = session.wait_for_texts(
            "api-hot",
            "worker-warn",
            "batch-req",
            "Pods",
            absent=("FailedScheduling", "BackOff"),
        )
        _assert_no_overflow(explorer, "explorer after closing the events screen")

        run_command(session, ":pulse")
        session.wait_for_texts("Ready: 2/2", "Warnings: 1")
        session.press("n")
        nodes = session.wait_for_texts("worker-alpha", "worker-hot", absent=("Ready: 2/2",))
        _assert_no_overflow(nodes, "nodes quick-jump from the overview")
