"""Self-contained real-terminal tests for Wave 3A interactive TUI features."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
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
    from collections.abc import Callable, Generator

pytestmark = pytest.mark.terminal

JsonObject = dict[str, Any]

REPO_ROOT = Path(__file__).resolve().parent.parent
NAMESPACE = "storefront"
CONTEXT_NAME = "demo-cluster"
TERMINAL_SIZE = "118x36"

CORE_API = "/api/v1"
METRICS_API = "/apis/metrics.k8s.io/v1beta1"

NAMESPACES_PATH = f"{CORE_API}/namespaces"
PODS_NS_PATH = f"{CORE_API}/namespaces/{NAMESPACE}/pods"
SERVICES_NS_PATH = f"{CORE_API}/namespaces/{NAMESPACE}/services"
NODE_METRICS_PATH = f"{METRICS_API}/nodes"
POD_METRICS_NS_PATH = f"{METRICS_API}/namespaces/{NAMESPACE}/pods"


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


def _meta(
    name: str,
    *,
    namespace: str | None = NAMESPACE,
    minutes_ago: int = 15,
    labels: dict[str, str] | None = None,
) -> JsonObject:
    metadata: JsonObject = {
        "name": name,
        "uid": f"uid-{name}",
        "creationTimestamp": _iso_ago(minutes_ago),
    }
    if namespace is not None:
        metadata["namespace"] = namespace
    if labels is not None:
        metadata["labels"] = dict(labels)
    return metadata


def _pod(
    name: str,
    *,
    containers: list[tuple[str, list[JsonObject]]],
    labels: dict[str, str],
    pod_ip: str,
    minutes_ago: int = 20,
) -> JsonObject:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": _meta(name, labels=labels, minutes_ago=minutes_ago),
        "spec": {
            "nodeName": "node-1",
            "containers": [
                {
                    "name": container_name,
                    "image": f"{container_name}:latest",
                    "ports": ports,
                }
                for container_name, ports in containers
            ],
        },
        "status": {
            "phase": "Running",
            "podIP": pod_ip,
            "containerStatuses": [
                {"name": container_name, "ready": True, "restartCount": 0}
                for container_name, _ in containers
            ],
        },
    }


def _service(
    name: str,
    *,
    selector: dict[str, str],
    ports: list[JsonObject],
    minutes_ago: int = 45,
) -> JsonObject:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": _meta(name, minutes_ago=minutes_ago),
        "spec": {
            "type": "ClusterIP",
            "clusterIP": "10.96.0.20",
            "selector": selector,
            "ports": ports,
        },
    }


def _build_fixtures() -> dict[str, list[JsonObject]]:
    return {
        "namespaces": [
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": _meta(NAMESPACE, namespace=None, minutes_ago=300),
            }
        ],
        "pods": [
            _pod(
                "api-single",
                containers=[("app", [{"containerPort": 8080, "protocol": "TCP", "name": "http"}])],
                labels={"app": "api"},
                pod_ip="10.244.0.10",
            ),
            _pod(
                "web-multi",
                containers=[
                    ("web", [{"containerPort": 8000, "protocol": "TCP", "name": "web"}]),
                    ("sidecar", [{"containerPort": 9091, "protocol": "TCP", "name": "metrics"}]),
                ],
                labels={"app": "web"},
                pod_ip="10.244.0.11",
            ),
        ],
        "services": [
            _service(
                "payments-svc",
                selector={"app": "payments"},
                ports=[{"port": 9090, "protocol": "TCP", "name": "grpc"}],
            )
        ],
    }


def _matches_label_selector(metadata: object, selector: str) -> bool:
    labels: object = metadata.get("labels") if isinstance(metadata, dict) else None
    if not isinstance(labels, dict):
        labels = {}
    for raw_part in selector.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if "!=" in part:
            key, value = part.split("!=", 1)
            if labels.get(key) == value:
                return False
        elif "=" in part:
            key, value = part.split("=", 1)
            if labels.get(key) != value:
                return False
        elif part not in labels:
            return False
    return True


def _filter_items(
    items: list[JsonObject],
    *,
    namespace: str | None,
    query: dict[str, list[str]],
) -> list[JsonObject]:
    label_selector = query.get("labelSelector", [""])[0]
    selected: list[JsonObject] = []
    for item in items:
        metadata = item.get("metadata")
        if namespace is not None and (
            not isinstance(metadata, dict) or metadata.get("namespace") != namespace
        ):
            continue
        if label_selector and not _matches_label_selector(metadata, label_selector):
            continue
        selected.append(item)
    return selected


class _Wave3aFakeCluster:
    """In-process fake Kubernetes API server for real-terminal Wave 3A TUI tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        data = _build_fixtures()
        self._routes: dict[str, tuple[list[JsonObject], str | None]] = {
            NAMESPACES_PATH: (data["namespaces"], None),
            PODS_NS_PATH: (data["pods"], NAMESPACE),
            SERVICES_NS_PATH: (data["services"], NAMESPACE),
        }
        self._queries: list[tuple[str, dict[str, str]]] = []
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

    def recorded_queries(self) -> list[tuple[str, dict[str, str]]]:
        with self._lock:
            return list(self._queries)

    def _record_query(self, path: str, query: dict[str, list[str]]) -> None:
        params = {key: values[0] for key, values in query.items() if values}
        with self._lock:
            self._queries.append((path, params))

    def _handle_get(self, path: str, query: dict[str, list[str]]) -> tuple[int, str, bytes]:
        if query.get("watch") == ["true"]:
            return 404, "application/json", json.dumps(_status_404("watch disabled")).encode()
        self._record_query(path, query)
        if path in {NODE_METRICS_PATH, POD_METRICS_NS_PATH} or path.startswith(f"{METRICS_API}/"):
            return 404, "application/json", json.dumps(_status_404("metrics unavailable")).encode()
        route = self._routes.get(path)
        if route is not None:
            items, ns_filter = route
            with self._lock:
                selected = _filter_items(items, namespace=ns_filter, query=query)
                body = json.dumps({"items": selected}).encode()
            return 200, "application/json", body
        base, _, name = path.rpartition("/")
        route = self._routes.get(base) if base else None
        if route is not None and name:
            items, ns_filter = route
            with self._lock:
                selected = _filter_items(items, namespace=ns_filter, query={})
                for item in selected:
                    metadata = item.get("metadata")
                    if isinstance(metadata, dict) and metadata.get("name") == name:
                        return 200, "application/json", json.dumps(item).encode()
        return (
            404,
            "application/json",
            json.dumps(_status_404(f"unknown path: {path}")).encode(),
        )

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


def _write_fake_kubectl(path: Path) -> None:
    script = f"""#!{sys.executable}
from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path


def main() -> int:
    argv = sys.argv[1:]
    log_path = Path(os.environ["KUNO_FAKE_KUBECTL_LOG"])
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({{"argv": argv, "pid": os.getpid()}}) + "\\n")
        handle.flush()

    if "exec" in argv:
        sys.stdout.write("FAKE_SHELL_SESSION\\n")
        sys.stdout.flush()
        return 0

    if "port-forward" in argv:
        pids_dir = Path(os.environ["KUNO_FAKE_PF_PIDS_DIR"])
        pid_file = pids_dir / f"{{os.getpid()}}.pid"
        pid_file.write_text(str(os.getpid()), encoding="utf-8")

        local_raw, remote_raw = argv[-1].split(":", 1)
        local_port = int(local_raw)
        remote_port = int(remote_raw)
        if local_port == 0:
            bound = 43210 if remote_port == 8080 else 43211
        else:
            bound = local_port

        def _handle_sigterm(_signum: int, _frame: object) -> None:
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, _handle_sigterm)
        sys.stdout.write(f"Forwarding from 127.0.0.1:{{bound}} -> {{remote_port}}\\n")
        sys.stdout.flush()
        while True:
            time.sleep(0.1)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)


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


def _is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _cleanup_stray_pids(pf_pids_dir: Path) -> None:
    if not pf_pids_dir.exists():
        return
    for pid_file in pf_pids_dir.glob("*.pid"):
        with suppress(ValueError, OSError):
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            if _is_pid_alive(pid):
                with suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, signal.SIGTERM)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and _is_pid_alive(pid):
                    time.sleep(0.05)
                if _is_pid_alive(pid):
                    with suppress(ProcessLookupError, PermissionError):
                        os.kill(pid, signal.SIGKILL)


class _Wave3aTuSession:
    """Thin wrapper around a live `tu` session connected to `_Wave3aFakeCluster`."""

    def __init__(
        self,
        name: str,
        cluster: _Wave3aFakeCluster,
        *,
        kubeconfig: Path,
        kubectl_log: Path,
        pf_pids_dir: Path,
    ) -> None:
        self.name = name
        self.cluster = cluster
        self.kubeconfig = kubeconfig
        self.kubectl_log = kubectl_log
        self.pf_pids_dir = pf_pids_dir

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

    def wait_for_texts(
        self,
        *texts: str,
        absent: tuple[str, ...] = (),
        timeout_ms: int = 10_000,
    ) -> str:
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

    def wait_absent(self, pattern: str, *, timeout_ms: int = 10_000) -> str:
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


def run_command(session: _Wave3aTuSession, command: str) -> None:
    """Open the command bar, type ``command``, submit it, and wait for the bar to close."""
    cmd = command.lstrip(":")
    session.press(":")
    session.wait_text(r"│:│.*command")
    session.type_text(cmd)
    session.wait_text(r"│:│.*" + re.escape(cmd))
    session.press("Enter")
    session.wait_absent(r"│:│")


def _wait_until(
    predicate: Callable[[], bool],
    *,
    description: str,
    timeout_s: float = 8.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {description}")


def _read_kubectl_log(log_path: Path) -> list[JsonObject]:
    if not log_path.exists():
        return []
    entries: list[JsonObject] = []
    for raw_line in log_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parsed: object = json.loads(line)
        if isinstance(parsed, dict):
            entries.append(parsed)
    return entries


def _read_pf_pids(pf_pids_dir: Path) -> list[int]:
    if not pf_pids_dir.exists():
        return []
    pids: list[int] = []
    for pid_file in sorted(pf_pids_dir.glob("*.pid")):
        raw = pid_file.read_text(encoding="utf-8").strip()
        if raw:
            pids.append(int(raw))
    return pids


@contextmanager
def open_wave3a_session(*, extra_args: tuple[str, ...] = ()) -> Generator[_Wave3aTuSession]:
    """Launch `kuno` inside a real `tu` PTY backed by `_Wave3aFakeCluster` and fake `kubectl`."""
    _require_tu()
    cluster = _Wave3aFakeCluster()
    cluster.start()
    session_name = f"kuno-wave3a-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        with tempfile.TemporaryDirectory(prefix="kuno-wave3a-tui-") as tmp:
            tmp_dir = Path(tmp)
            kubeconfig = tmp_dir / "kubeconfig"
            home_dir = tmp_dir / "home"
            cache_dir = tmp_dir / "cache"
            bin_dir = tmp_dir / "bin"
            pf_pids_dir = tmp_dir / "pf-pids"
            kubectl_log = tmp_dir / "kubectl.log"
            home_dir.mkdir()
            cache_dir.mkdir()
            bin_dir.mkdir()
            pf_pids_dir.mkdir()
            _write_kubeconfig(kubeconfig, cluster.url)
            _write_fake_kubectl(bin_dir / "kubectl")
            env_path = f"{bin_dir}:{os.environ.get('PATH', '')}"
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
                    "KUBECONFIG=/nonexistent/kuno-missing-kubeconfig",
                    "--env",
                    f"HOME={home_dir}",
                    "--env",
                    f"XDG_CACHE_HOME={cache_dir}",
                    "--env",
                    f"PATH={env_path}",
                    "--env",
                    f"KUNO_FAKE_KUBECTL_LOG={kubectl_log}",
                    "--env",
                    f"KUNO_FAKE_PF_PIDS_DIR={pf_pids_dir}",
                    "--",
                    sys.executable,
                    "-m",
                    "kuno",
                    "--kubeconfig",
                    str(kubeconfig),
                    *extra_args,
                )
                session = _Wave3aTuSession(
                    session_name,
                    cluster,
                    kubeconfig=kubeconfig,
                    kubectl_log=kubectl_log,
                    pf_pids_dir=pf_pids_dir,
                )
                session.wait_text("api-single", timeout_ms=15_000)
                yield session
            finally:
                _run_tu("kill", "--name", session_name, check=False)
                _cleanup_stray_pids(pf_pids_dir)
    finally:
        cluster.close()
        active_names = [entry.get("name") for entry in _list_sessions()]
        assert session_name not in active_names, f"tu session leaked: {session_name}"


def test_wave3a_tui_kubeconfig_flag_and_shell_exec() -> None:
    with open_wave3a_session() as session:
        screen = session.wait_for_texts("api-single", "web-multi", CONTEXT_NAME, NAMESPACE)
        assert "▍" not in screen, f"unexpected horizontal overflow:\n{screen}"

        session.press("s")
        _wait_until(
            lambda: len(_read_kubectl_log(session.kubectl_log)) >= 1,
            description="first fake kubectl exec call",
        )
        first_exec = _read_kubectl_log(session.kubectl_log)[0]["argv"]
        assert isinstance(first_exec, list)
        expected_prefix = [
            "--kubeconfig",
            str(session.kubeconfig),
            "--context",
            CONTEXT_NAME,
            "-n",
            NAMESPACE,
            "exec",
            "-it",
            "api-single",
            "-c",
            "app",
            "--",
        ]
        assert first_exec[: len(expected_prefix)] == expected_prefix, f"got argv={first_exec!r}"

        restored = session.wait_for_texts("api-single", "web-multi")
        assert "▍" not in restored, f"unexpected horizontal overflow after shell exit:\n{restored}"

        session.press("j")
        session.press("s")
        picker = session.wait_for_texts("Shell — pod/web-multi", "web", "sidecar")
        assert "▍" not in picker, f"unexpected horizontal overflow in container picker:\n{picker}"

        session.press("j", "Enter")
        _wait_until(
            lambda: len(_read_kubectl_log(session.kubectl_log)) >= 2,
            description="second fake kubectl exec call",
        )
        second_exec = _read_kubectl_log(session.kubectl_log)[1]["argv"]
        assert isinstance(second_exec, list)
        expected_second_prefix = [
            "--kubeconfig",
            str(session.kubeconfig),
            "--context",
            CONTEXT_NAME,
            "-n",
            NAMESPACE,
            "exec",
            "-it",
            "web-multi",
            "-c",
            "sidecar",
            "--",
        ]
        assert second_exec[: len(expected_second_prefix)] == expected_second_prefix, (
            f"got argv={second_exec!r}"
        )

        restored_after_multi = session.wait_for_texts(
            "api-single",
            "web-multi",
            absent=("Shell — pod/web-multi",),
        )
        assert "▍" not in restored_after_multi, (
            f"unexpected horizontal overflow after multi-container shell:\n{restored_after_multi}"
        )

    with open_wave3a_session(extra_args=("--readonly",)) as ro_session:
        ro_screen = ro_session.wait_for_texts("api-single", "[RO]")
        assert "▍" not in ro_screen
        ro_session.press("s")
        ro_session.wait_text("Read-only mode")
        assert _read_kubectl_log(ro_session.kubectl_log) == []


def test_wave3a_tui_port_forward_lifecycle_and_readonly() -> None:
    with open_wave3a_session(extra_args=("--readonly",)) as session:
        initial = session.wait_for_texts("api-single", "[RO]")
        assert "▍" not in initial

        session.press("F")
        pod_pf_modal = session.wait_for_texts(
            "Port-forward — pod/api-single",
            "Detected: 8080/TCP (http)",
        )
        assert "▍" not in pod_pf_modal, (
            f"unexpected horizontal overflow in PF modal:\n{pod_pf_modal}"
        )
        session.press("Enter")
        status_pf1 = session.wait_for_texts(
            "pf: 1",
            "[RO]",
            absent=("Port-forward — pod/api-single",),
        )
        assert "▍" not in status_pf1

        run_command(session, ":pf")
        pf_screen_1 = session.wait_for_texts("pod/api-single", "Active", "8080 -> 8080")
        assert "▍" not in pf_screen_1, f"unexpected horizontal overflow in :pf:\n{pf_screen_1}"

        session.press("i")
        pf_info_screen = session.wait_for_texts(
            "pod/api-single",
            "8080 -> 8080",
            "Active",
            "Port-Forward Info",
        )
        assert "▍" not in pf_info_screen, (
            f"unexpected horizontal overflow in :pf with info open:\n{pf_info_screen}"
        )
        session.press("i")
        session.wait_absent("Port-Forward Info")

        run_command(session, ":svc")
        svc_screen = session.wait_for_texts("payments-svc")
        assert "▍" not in svc_screen
        session.press("F")
        svc_pf_modal = session.wait_for_texts(
            "Port-forward — svc/payments-svc",
            "Detected: 9090/TCP (grpc)",
        )
        assert "▍" not in svc_pf_modal
        session.press("Enter")
        session.wait_for_texts(
            "pf: 2",
            absent=("Port-forward — svc/payments-svc",),
        )

        run_command(session, ":pf")
        pf_screen_2 = session.wait_for_texts(
            "pod/api-single",
            "8080 -> 8080",
            "svc/payments-svc",
            "9090 -> 9090",
        )
        assert "▍" not in pf_screen_2, f"unexpected horizontal overflow in :pf:\n{pf_screen_2}"

        _wait_until(
            lambda: len(_read_pf_pids(session.pf_pids_dir)) == 2,
            description="two port-forward PID files",
        )
        pf_pids = _read_pf_pids(session.pf_pids_dir)
        assert len(pf_pids) == 2
        assert all(_is_pid_alive(pid) for pid in pf_pids), f"expected 2 live PIDs, got {pf_pids!r}"

        log_entries = _read_kubectl_log(session.kubectl_log)
        pod_pf_pid = next(
            int(entry["pid"])
            for entry in log_entries
            if isinstance(entry.get("argv"), list) and "pod/api-single" in entry["argv"]
        )
        svc_pf_pid = next(
            int(entry["pid"])
            for entry in log_entries
            if isinstance(entry.get("argv"), list) and "svc/payments-svc" in entry["argv"]
        )
        assert {pod_pf_pid, svc_pf_pid} == set(pf_pids)

        session.press("Ctrl+D")
        session.wait_for_texts("pf: 1", "svc/payments-svc")
        session.wait_absent("pod/api-single", timeout_ms=10_000)

        _wait_until(
            lambda: not _is_pid_alive(pod_pf_pid),
            description=f"pod/api-single port-forward PID {pod_pf_pid} to exit",
            timeout_s=5.0,
        )
        assert _is_pid_alive(svc_pf_pid), "second tunnel should still be running"

        run_command(session, ":q")
        _wait_until(
            lambda: (st := session.status()).get("alive") is False and st.get("exit_code") == 0,
            description="kuno to exit cleanly after :q",
            timeout_s=10.0,
        )
        final_status = session.status()
        assert final_status.get("alive") is False
        assert final_status.get("exit_code") == 0

        _wait_until(
            lambda: not _is_pid_alive(svc_pf_pid),
            description=f"svc/payments-svc port-forward PID {svc_pf_pid} to exit on quit",
            timeout_s=5.0,
        )
