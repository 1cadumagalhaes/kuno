"""Shared real-terminal harness backed by ``terminal-use`` (``tu``) and a fake Kubernetes API."""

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
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

ROOT = Path(__file__).resolve().parents[1]
SIZE = "118x36"
CONTEXT = "demo-cluster"
NAMESPACE = "storefront"
NAMESPACES = ("default", "kube-system", NAMESPACE)

# Fixture pod tuples: name, container, restarts, age in minutes, cpu usage, memory usage.
PODS: tuple[tuple[str, str, int, int, str, str], ...] = (
    ("storefront-7d9f", "web", 0, 12, "24m", "48Mi"),
    ("catalog-55bd", "api", 0, 18, "31m", "72Mi"),
    ("checkout-2a10", "api", 1, 24, "42m", "96Mi"),
    ("worker-6f83", "jobs", 0, 31, "18m", "40Mi"),
)

EXPECTED_TEXT: tuple[str, ...] = (
    "ctx: demo-cluster",
    "ns: storefront",
    "4 pods",
    "storefront-7d9f",
    "catalog-55bd",
    "checkout-2a10",
    "worker-6f83",
)


def _stamp(minutes_ago: int) -> str:
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    return (now - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def make_pod(
    name: str,
    container: str,
    restarts: int,
    age_minutes: int,
    *,
    namespace: str = NAMESPACE,
) -> dict[str, Any]:
    """Build a fixture Kubernetes Pod object."""
    created = _stamp(age_minutes)
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": namespace, "creationTimestamp": created},
        "spec": {
            "nodeName": "node-a",
            "containers": [{"name": container, "image": f"example.invalid/{name}:1.4.2"}],
        },
        "status": {
            "phase": "Running",
            "podIP": "10.0.1.20",
            "hostIP": "10.0.0.7",
            "qosClass": "BestEffort",
            "startTime": created,
            "containerStatuses": [
                {
                    "name": container,
                    "ready": True,
                    "restartCount": restarts,
                    "state": {"running": {"startedAt": created}},
                }
            ],
        },
    }


def make_event(
    pod_name: str,
    *,
    reason: str = "Scheduled",
    message: str | None = None,
    event_type: str = "Normal",
    namespace: str = NAMESPACE,
    age_minutes: int = 12,
) -> dict[str, Any]:
    """Build a fixture Kubernetes Event object targeting a Pod."""
    stamp = _stamp(age_minutes)
    return {
        "apiVersion": "v1",
        "kind": "Event",
        "metadata": {
            "name": f"{pod_name}.{reason.lower()}",
            "namespace": namespace,
            "creationTimestamp": stamp,
        },
        "involvedObject": {"kind": "Pod", "name": pod_name, "namespace": namespace},
        "reason": reason,
        "message": message if message is not None else f"Assigned {pod_name} to node-a",
        "type": event_type,
        "count": 1,
        "firstTimestamp": stamp,
        "lastTimestamp": stamp,
    }


def make_log_text(pod_name: str) -> str:
    """Return plain and JSON fixture log lines for a pod."""
    return f'booting {pod_name}\n{{"level":"info","msg":"order accepted","id":"ord-42"}}\n'


def _default_pods() -> list[dict[str, Any]]:
    return [make_pod(*entry[:4]) for entry in PODS]


def _default_events() -> list[dict[str, Any]]:
    return [make_event("storefront-7d9f")]


def _parse_field_selector(raw: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for item in raw.split(","):
        key, sep, value = item.partition("=")
        if sep:
            pairs[key.strip()] = value.strip()
    return pairs


def _event_matches(event: dict[str, Any], selector: dict[str, str]) -> bool:
    involved = event.get("involvedObject")
    if not isinstance(involved, dict):
        return False
    expected_name = selector.get("involvedObject.name")
    expected_kind = selector.get("involvedObject.kind")
    if expected_name is not None and involved.get("name") != expected_name:
        return False
    return not (expected_kind is not None and involved.get("kind") != expected_kind)


def _metrics_for(pods: Sequence[dict[str, Any]]) -> dict[str, Any]:
    usage_by_name = {name: (cpu, mem) for name, _c, _r, _a, cpu, mem in PODS}
    items: list[dict[str, Any]] = []
    for pod in pods:
        metadata = pod["metadata"]
        name = str(metadata["name"])
        namespace = str(metadata["namespace"])
        containers = pod["spec"]["containers"]
        container_name = str(containers[0]["name"])
        cpu, mem = usage_by_name.get(name, ("10m", "32Mi"))
        items.append(
            {
                "metadata": {"name": name, "namespace": namespace},
                "timestamp": _stamp(1),
                "window": "30s",
                "containers": [{"name": container_name, "usage": {"cpu": cpu, "memory": mem}}],
            }
        )
    return {"kind": "PodMetricsList", "apiVersion": "metrics.k8s.io/v1beta1", "items": items}


def _not_found(message: str = "not found") -> dict[str, Any]:
    return {"kind": "Status", "status": "Failure", "code": 404, "message": message}


class FakeKubeCluster:
    """Thread-safe local fake Kubernetes HTTP server for real-terminal tests."""

    def __init__(
        self,
        *,
        pods: Sequence[dict[str, Any]] | None = None,
        events: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._pods: list[dict[str, Any]] = list(pods) if pods is not None else _default_pods()
        self._events: list[dict[str, Any]] = (
            list(events) if events is not None else _default_events()
        )
        self._deleted_paths: list[str] = []
        self._requests: list[tuple[str, str]] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self))
        self.server.daemon_threads = True
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    @property
    def deleted_paths(self) -> list[str]:
        with self._lock:
            return list(self._deleted_paths)

    @property
    def requests(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self._requests)

    def start(self) -> FakeKubeCluster:
        self._thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5.0)

    def __enter__(self) -> FakeKubeCluster:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def record_request(self, method: str, target: str) -> None:
        with self._lock:
            self._requests.append((method, target))

    def list_pods(self, namespace: str) -> list[dict[str, Any]]:
        with self._lock:
            return [pod for pod in self._pods if pod["metadata"]["namespace"] == namespace]

    def get_pod(self, namespace: str, name: str) -> dict[str, Any] | None:
        with self._lock:
            for pod in self._pods:
                meta = pod["metadata"]
                if meta["namespace"] == namespace and meta["name"] == name:
                    return pod
        return None

    def delete_pod(self, namespace: str, name: str, path: str) -> bool:
        with self._lock:
            for idx, pod in enumerate(self._pods):
                meta = pod["metadata"]
                if meta["namespace"] == namespace and meta["name"] == name:
                    del self._pods[idx]
                    self._deleted_paths.append(path)
                    return True
        return False

    def list_events(self, namespace: str, field_selector: str | None) -> list[dict[str, Any]]:
        selector = _parse_field_selector(field_selector) if field_selector is not None else {}
        with self._lock:
            return [
                event
                for event in self._events
                if event["metadata"]["namespace"] == namespace and _event_matches(event, selector)
            ]

    def handle_get(self, path: str, query: dict[str, list[str]]) -> tuple[int, str, bytes]:
        if query.get("watch") == ["true"]:
            return _json_reply(404, _not_found("no watch"))
        if path == "/api/v1/namespaces":
            items = [
                {"metadata": {"name": name}, "status": {"phase": "Active"}} for name in NAMESPACES
            ]
            return _json_reply(
                200,
                {"kind": "NamespaceList", "metadata": {"resourceVersion": "10"}, "items": items},
            )
        return self._route_namespaced_get(path, query)

    def _route_namespaced_get(
        self, path: str, query: dict[str, list[str]]
    ) -> tuple[int, str, bytes]:
        parts = path.strip("/").split("/")
        if _is_metrics_pods(parts):
            return _json_reply(200, _metrics_for(self.list_pods(parts[4])))
        if len(parts) < 5 or parts[:3] != ["api", "v1", "namespaces"]:
            return _json_reply(404, _not_found())
        namespace, resource = parts[3], parts[4]
        if resource == "events" and len(parts) == 5:
            selector = query["fieldSelector"][0] if "fieldSelector" in query else None
            return _json_reply(
                200, {"kind": "EventList", "items": self.list_events(namespace, selector)}
            )
        if resource == "pods":
            return self._route_pods_get(namespace, parts[5:], query)
        return _json_reply(404, _not_found())

    def _route_pods_get(
        self, namespace: str, tail: list[str], query: dict[str, list[str]]
    ) -> tuple[int, str, bytes]:
        if not tail:
            return _json_reply(
                200,
                {
                    "kind": "PodList",
                    "metadata": {"resourceVersion": "10"},
                    "items": self.list_pods(namespace),
                },
            )
        pod_name = tail[0]
        if len(tail) == 1:
            pod = self.get_pod(namespace, pod_name)
            return _json_reply(200, pod) if pod is not None else _json_reply(404, _not_found())
        if len(tail) == 2 and tail[1] == "log":
            body = "" if query.get("follow") == ["true"] else make_log_text(pod_name)
            return 200, "text/plain; charset=utf-8", body.encode("utf-8")
        return _json_reply(404, _not_found())

    def handle_delete(self, path: str) -> tuple[int, str, bytes]:
        parts = path.strip("/").split("/")
        if (
            len(parts) == 6
            and parts[:3] == ["api", "v1", "namespaces"]
            and parts[4] == "pods"
            and self.delete_pod(parts[3], parts[5], path)
        ):
            return _json_reply(200, {"kind": "Status", "status": "Success"})
        return _json_reply(404, _not_found())


def _is_metrics_pods(parts: list[str]) -> bool:
    return (
        len(parts) == 6
        and parts[:4] == ["apis", "metrics.k8s.io", "v1beta1", "namespaces"]
        and parts[5] == "pods"
    )


def _json_reply(status: int, payload: object) -> tuple[int, str, bytes]:
    return status, "application/json", json.dumps(payload).encode("utf-8")


def _make_handler(cluster: FakeKubeCluster) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        @override
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _respond(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self) -> None:
            cluster.record_request("GET", self.path)
            parsed = urlparse(self.path)
            status, content_type, body = cluster.handle_get(parsed.path, parse_qs(parsed.query))
            self._respond(status, content_type, body)

        def do_DELETE(self) -> None:
            cluster.record_request("DELETE", self.path)
            parsed = urlparse(self.path)
            status, content_type, body = cluster.handle_delete(parsed.path)
            self._respond(status, content_type, body)

    return _Handler


def make_kubeconfig(port: int, *, context: str = CONTEXT, namespace: str = NAMESPACE) -> str:
    """Return a minimal kubeconfig targeting the local fake Kubernetes server."""
    return f"""apiVersion: v1
kind: Config
current-context: {context}
clusters:
  - name: demo
    cluster:
      server: http://127.0.0.1:{port}
contexts:
  - name: {context}
    context:
      cluster: demo
      user: demo
      namespace: {namespace}
users:
  - name: demo
    user:
      token: fake-token
"""


@dataclass(frozen=True, slots=True)
class IsolatedEnv:
    """Temporary filesystem layout isolating kuno from the operator's real config and cache."""

    root: Path
    kubeconfig: Path
    home: Path
    xdg_cache_home: Path

    @property
    def config_path(self) -> Path:
        return self.home / ".config" / "kuno" / "config.toml"

    def env_args(self) -> list[str]:
        return [
            "--env",
            f"KUBECONFIG={self.kubeconfig}",
            "--env",
            f"HOME={self.home}",
            "--env",
            f"XDG_CACHE_HOME={self.xdg_cache_home}",
        ]


@contextmanager
def isolated_env(
    port: int,
    *,
    theme: str | None = None,
    context: str = CONTEXT,
    namespace: str = NAMESPACE,
) -> Generator[IsolatedEnv]:
    """Create an isolated kubeconfig, HOME, XDG_CACHE_HOME, and optional kuno config.toml."""
    with tempfile.TemporaryDirectory(prefix="kuno-tu-") as tmp:
        root = Path(tmp)
        kubeconfig = root / "kubeconfig"
        kubeconfig.write_text(
            make_kubeconfig(port, context=context, namespace=namespace), encoding="utf-8"
        )
        home = root / "home"
        home.mkdir()
        xdg_cache_home = root / "cache"
        xdg_cache_home.mkdir()
        env = IsolatedEnv(
            root=root,
            kubeconfig=kubeconfig,
            home=home,
            xdg_cache_home=xdg_cache_home,
        )
        if theme is not None:
            env.config_path.parent.mkdir(parents=True, exist_ok=True)
            env.config_path.write_text(f'[ui]\ntheme = "{theme}"\n', encoding="utf-8")
        yield env


def find_tu() -> str | None:
    """Return the path to ``tu`` on PATH, or None if not installed."""
    return shutil.which("tu")


def run_tu(
    *args: str, check: bool = True, timeout: float = 90.0
) -> subprocess.CompletedProcess[str]:
    """Execute one ``tu`` CLI command."""
    tu = find_tu()
    if tu is None:
        raise RuntimeError("terminal-use (tu) is not installed; run `make dev-tools`")
    return subprocess.run(  # noqa: S603
        [tu, *args], capture_output=True, text=True, check=check, timeout=timeout
    )


def list_sessions() -> list[dict[str, Any]]:
    """Return the JSON list of active/known ``tu`` sessions."""
    result = run_tu("list", "--json")
    data: object = json.loads(result.stdout)
    if not isinstance(data, list):
        raise TypeError(f"unexpected `tu list --json` output: {result.stdout!r}")
    return data


def unique_session_name(prefix: str = "kuno-tu") -> str:
    """Return a collision-resistant ``tu`` session name."""
    return f"{prefix}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


class TuSession:
    """Context manager wrapping a single ``tu`` terminal session."""

    def __init__(
        self,
        *,
        env: IsolatedEnv,
        size: str = SIZE,
        cwd: Path = ROOT,
        name: str | None = None,
        context: str = CONTEXT,
        namespace: str = NAMESPACE,
        command: Sequence[str] | None = None,
    ) -> None:
        self.env = env
        self.size = size
        self.cwd = cwd
        self.name = name if name is not None else unique_session_name()
        self.command = (
            list(command)
            if command is not None
            else [sys.executable, "-m", "kuno", "-c", context, "-n", namespace]
        )

    def start(self) -> TuSession:
        run_tu(
            "run",
            "--name",
            self.name,
            "--size",
            self.size,
            "--cwd",
            str(self.cwd),
            *self.env.env_args(),
            "--",
            *self.command,
        )
        return self

    def __enter__(self) -> TuSession:
        try:
            return self.start()
        except BaseException:
            self.kill()
            raise

    def __exit__(self, *_exc: object) -> None:
        self.kill()

    def wait_text(self, pattern: str, *, timeout_ms: int = 25000) -> str:
        run_tu("wait", "--name", self.name, "--text", pattern, "--timeout", str(timeout_ms))
        return self.screenshot_text()

    def wait_absent(self, pattern: str, *, timeout_s: float = 10.0) -> str:
        regex = re.compile(pattern)
        deadline = time.monotonic() + timeout_s
        while True:
            screen = self.screenshot_text()
            if regex.search(screen) is None:
                return screen
            if time.monotonic() >= deadline:
                raise TimeoutError(f"pattern {pattern!r} remained on screen after {timeout_s}s")
            time.sleep(0.05)

    def wait_stable(self, *, stable_ms: int = 300, timeout_ms: int = 5000) -> None:
        run_tu(
            "wait",
            "--name",
            self.name,
            "--stable",
            str(stable_ms),
            "--timeout",
            str(timeout_ms),
        )

    def press(self, *keys: str) -> None:
        run_tu("press", "--name", self.name, *keys)

    def type_text(self, text: str) -> None:
        run_tu("type", "--name", self.name, text)

    def screenshot_text(self) -> str:
        result = run_tu("screenshot", "--name", self.name, "--json")
        payload: object = json.loads(result.stdout)
        if not isinstance(payload, dict):
            raise TypeError(f"unexpected `tu screenshot --json` output: {result.stdout!r}")
        content = payload.get("content", "")
        return str(content)

    def screenshot_png(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        run_tu("screenshot", "--name", self.name, "--png", "--no-cursor", "-o", str(path))

    def status(self) -> dict[str, Any]:
        result = run_tu("status", "--name", self.name, "--json")
        payload: object = json.loads(result.stdout)
        if not isinstance(payload, dict):
            raise TypeError(f"unexpected `tu status --json` output: {result.stdout!r}")
        return payload

    def wait_exit(self, *, timeout_s: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        while True:
            state = self.status()
            if not state.get("alive", True):
                return state
            if time.monotonic() >= deadline:
                raise TimeoutError(f"tu session {self.name!r} did not exit within {timeout_s}s")
            time.sleep(0.05)

    def kill(self) -> None:
        if find_tu() is not None:
            run_tu("kill", "--name", self.name, check=False)
