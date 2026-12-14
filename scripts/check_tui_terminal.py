"""Run the real kuno CLI under terminal-use (`tu`) against a fake Kubernetes API.

This is the real-terminal counterpart to `capture_site_screenshots.py`: it
exercises the actual CLI, kubeconfig loader, HTTP client and rendering inside a
headless terminal, asserts the pods screen rendered, and can save a PNG.

    uv run python scripts/check_tui_terminal.py
    uv run python scripts/check_tui_terminal.py --png /tmp/kuno-tu.png --theme nord
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
SIZE = "118x36"
CONTEXT = "demo-cluster"
NAMESPACE = "storefront"

# name, container, restarts, age (minutes), cpu use, memory use
PODS = [
    ("storefront-7d9f", "web", 0, 12, "24m", "48Mi"),
    ("catalog-55bd", "api", 0, 18, "31m", "72Mi"),
    ("checkout-2a10", "api", 1, 24, "42m", "96Mi"),
    ("worker-6f83", "jobs", 0, 31, "18m", "40Mi"),
]

EXPECTED_TEXT = (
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


def _pod(name: str, container: str, restarts: int, age: int) -> dict:
    return {
        "metadata": {"name": name, "namespace": NAMESPACE, "creationTimestamp": _stamp(age)},
        "spec": {
            "nodeName": "node-a",
            "containers": [{"name": container, "image": f"example.invalid/{name}:1.4.2"}],
        },
        "status": {
            "phase": "Running",
            "podIP": "10.0.1.20",
            "hostIP": "10.0.0.7",
            "qosClass": "BestEffort",
            "startTime": _stamp(age),
            "containerStatuses": [
                {
                    "name": container,
                    "ready": True,
                    "restartCount": restarts,
                    "state": {"running": {"startedAt": _stamp(age)}},
                }
            ],
        },
    }


def _metrics() -> dict:
    items = [
        {
            "metadata": {"name": name, "namespace": NAMESPACE},
            "timestamp": _stamp(1),
            "window": "30s",
            "containers": [{"name": container, "usage": {"cpu": cpu, "memory": mem}}],
        }
        for name, container, _restarts, _age, cpu, mem in PODS
    ]
    return {"kind": "PodMetricsList", "apiVersion": "metrics.k8s.io/v1beta1", "items": items}


class _FakeApi(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        return

    def _send(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if "watch=true" in parsed.query:
            self._send(
                404, {"kind": "Status", "status": "Failure", "code": 404, "message": "no watch"}
            )
        elif path == "/api/v1/namespaces":
            items = [
                {"metadata": {"name": name}, "status": {"phase": "Active"}}
                for name in ("default", "kube-system", NAMESPACE)
            ]
            self._send(
                200,
                {"kind": "NamespaceList", "metadata": {"resourceVersion": "10"}, "items": items},
            )
        elif path == f"/api/v1/namespaces/{NAMESPACE}/pods":
            self._send(
                200,
                {
                    "kind": "PodList",
                    "metadata": {"resourceVersion": "10"},
                    "items": [_pod(*entry[:4]) for entry in PODS],
                },
            )
        elif path == f"/apis/metrics.k8s.io/v1beta1/namespaces/{NAMESPACE}/pods":
            self._send(200, _metrics())
        else:
            self._send(404, {"kind": "Status", "status": "Failure", "code": 404})


def _kubeconfig(port: int) -> str:
    return f"""apiVersion: v1
kind: Config
current-context: {CONTEXT}
clusters:
  - name: demo
    cluster:
      server: http://127.0.0.1:{port}
contexts:
  - name: {CONTEXT}
    context:
      cluster: demo
      user: demo
      namespace: {NAMESPACE}
users:
  - name: demo
    user:
      token: fake-token
"""


def _tu(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    tu = shutil.which("tu")
    if tu is None:
        raise RuntimeError("tu not found; run `make dev-tools` first")
    return subprocess.run(  # noqa: S603
        [tu, *args], capture_output=True, text=True, check=check, timeout=90
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--png", type=Path, help="write a PNG screenshot of the pods screen")
    parser.add_argument("--theme", help="ui.theme to write into the isolated config")
    parser.add_argument("--size", default=SIZE)
    args = parser.parse_args()

    if shutil.which("tu") is None:
        print("tu not found; run `make dev-tools` first", file=sys.stderr)
        return 1

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeApi)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = f"kuno-tui-{os.getpid()}"
    port = server.server_address[1]
    try:
        with tempfile.TemporaryDirectory(prefix="kuno-tu-") as tmp:
            tmp_path = Path(tmp)
            kubeconfig = tmp_path / "kubeconfig"
            kubeconfig.write_text(_kubeconfig(port), encoding="utf-8")
            home = tmp_path / "home"
            home.mkdir()
            if args.theme:
                config = home / ".config" / "kuno" / "config.toml"
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(f'[ui]\ntheme = "{args.theme}"\n', encoding="utf-8")

            try:
                _tu(
                    "run",
                    "--name",
                    session,
                    "--size",
                    args.size,
                    "--cwd",
                    str(ROOT),
                    "--env",
                    f"KUBECONFIG={kubeconfig}",
                    "--env",
                    f"HOME={home}",
                    "--",
                    sys.executable,
                    "-m",
                    "kuno",
                    "-c",
                    CONTEXT,
                    "-n",
                    NAMESPACE,
                )
                _tu(
                    "wait",
                    "--name",
                    session,
                    "--text",
                    "storefront-7d9f",
                    "--timeout",
                    "25000",
                )
                screen = _tu("screenshot", "--name", session, "--json")
                content = json.loads(screen.stdout).get("content", "")
                missing = [needle for needle in EXPECTED_TEXT if needle not in content]
                if missing:
                    print(
                        "screen missing expected text: " + ", ".join(missing),
                        file=sys.stderr,
                    )
                    print(content, file=sys.stderr)
                    return 1
                if args.png:
                    args.png.parent.mkdir(parents=True, exist_ok=True)
                    _tu(
                        "screenshot",
                        "--name",
                        session,
                        "--png",
                        "--no-cursor",
                        "-o",
                        str(args.png),
                    )
                    print(f"wrote {args.png}")
                print(f"tui check ok ({args.size}): {len(PODS)} pods rendered under tu")
                return 0
            finally:
                _tu("kill", "--name", session, check=False)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
