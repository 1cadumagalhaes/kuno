"""Headless integration tests for Wave 3A explorer features: kubeconfig, shell, port-forward."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager, contextmanager
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, cast

import pytest
from rich.text import Text
from tests.fakes import FakeKubeClient, raw_pod, raw_service
from textual.coordinate import Coordinate
from textual.widgets import Input, Static

from kuno.app import KunoApp
from kuno.config import KunoConfig
from kuno.ext import ENTRY_POINT_GROUP, load_extras
from kuno.models import ExplorerView, StartupConfig
from kuno.ui.explorer import ExplorerScreen, ExplorerTable
from kuno.ui.modals import ConfirmActionScreen, ContainerPickerScreen, PortForwardScreen

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Generator, Mapping
    from pathlib import Path
    from typing import TypeAlias

    from textual.pilot import Pilot

_JsonRoute: TypeAlias = (
    "dict[str, object] | Exception | Callable[[Mapping[str, str] | None], dict[str, object]]"
)

_CREATED = "2026-01-01T00:00:00Z"
_PODS = "/api/v1/namespaces/payments/pods"
_POD_METRICS = "/apis/metrics.k8s.io/v1beta1/namespaces/payments/pods"
_NAMESPACES = "/api/v1/namespaces"
_SERVICES = "/api/v1/namespaces/payments/services"
_CRONJOBS = "/apis/batch/v1/namespaces/payments/cronjobs"

_CUSTOM_KUBECONFIG = """apiVersion: v1
kind: Config
current-context: custom-ctx
clusters:
  - name: custom-cluster
    cluster:
      server: https://custom.example:6443
  - name: backup-cluster
    cluster:
      server: https://backup.example:6443
contexts:
  - name: custom-ctx
    context:
      cluster: custom-cluster
      user: custom-user
      namespace: custom-ns
  - name: backup-ctx
    context:
      cluster: backup-cluster
      user: backup-user
      namespace: default
users:
  - name: custom-user
    user:
      token: tok-custom
  - name: backup-user
    user:
      token: tok-backup
"""


def _cell_text(value: object) -> str:
    plain = getattr(value, "plain", None)
    return plain if isinstance(plain, str) else str(value)


def _static_text(widget: Static) -> str:
    rendered = widget.render()
    return rendered.plain if isinstance(rendered, Text) else str(rendered)


def _list(*items: dict[str, object]) -> dict[str, object]:
    return {"items": list(items)}


def _pod(
    name: str = "api-0",
    *,
    namespace: str = "payments",
    containers: tuple[str, ...] = ("app",),
    ports: list[dict[str, object]] | None = None,
    ephemeral: tuple[str, ...] = (),
) -> dict[str, object]:
    pod = raw_pod(name)
    metadata = cast("dict[str, object]", pod["metadata"])
    metadata["namespace"] = namespace
    spec = cast("dict[str, object]", pod["spec"])
    spec["containers"] = [
        {
            "name": cname,
            "image": "nginx:1.25",
            **({"ports": ports} if index == 0 and ports is not None else {}),
        }
        for index, cname in enumerate(containers)
    ]
    if ephemeral:
        spec["ephemeralContainers"] = [
            {"name": ename, "image": "busybox:1.36"} for ename in ephemeral
        ]
    status = cast("dict[str, object]", pod["status"])
    status["containerStatuses"] = [
        {"name": cname, "ready": True, "restartCount": 0} for cname in containers
    ]
    return pod


def _service(name: str = "web-svc", *, port: int = 8080) -> dict[str, object]:
    svc = raw_service(name)
    metadata = cast("dict[str, object]", svc["metadata"])
    metadata["namespace"] = "payments"
    spec = cast("dict[str, object]", svc["spec"])
    spec["ports"] = [{"name": "http", "port": port, "protocol": "TCP"}]
    return svc


def _cronjob(name: str = "nightly") -> dict[str, object]:
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {
            "name": name,
            "namespace": "payments",
            "creationTimestamp": _CREATED,
        },
        "spec": {"schedule": "0 2 * * *", "suspend": False},
        "status": {"lastScheduleTime": _CREATED, "active": []},
    }


def _base_routes() -> dict[str, _JsonRoute]:
    return {
        _PODS: _list(
            _pod("api-0", containers=("app",), ports=[{"containerPort": 8080, "name": "http"}])
        ),
        _POD_METRICS: _list(),
        _NAMESPACES: _list(),
        _SERVICES: _list(_service("web-svc", port=8080)),
        _CRONJOBS: _list(_cronjob("nightly")),
    }


class _FakePipe:
    def __init__(self, lines: list[bytes] | None = None) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        for line in lines or ():
            self._queue.put_nowait(line)
        self._eof = False

    def feed(self, data: bytes) -> None:
        self._queue.put_nowait(data)

    def close(self) -> None:
        if not self._eof:
            self._eof = True
            self._queue.put_nowait(b"")

    async def readline(self) -> bytes:
        return await self._queue.get()

    async def read(self, _n: int = -1) -> bytes:
        return await self._queue.get()


class _FakeProcess:
    def __init__(self, stdout_lines: list[bytes]) -> None:
        self.stdout = _FakePipe(stdout_lines)
        self.stderr = _FakePipe()
        self.returncode: int | None = None
        self._done = asyncio.Event()
        self.terminated = False

    def terminate(self) -> None:
        self.terminated = True
        if self.returncode is None:
            self.returncode = 0
        self.stdout.close()
        self.stderr.close()
        self._done.set()

    def kill(self) -> None:
        self.returncode = -9
        self.stdout.close()
        self.stderr.close()
        self._done.set()

    async def wait(self) -> int:
        await self._done.wait()
        return 0 if self.returncode is None else self.returncode


class _Mounted:
    def __init__(
        self,
        app: KunoApp,
        pilot: Pilot[None],
        clients: list[FakeKubeClient],
        notifications: list[tuple[str, str]],
        spawned_commands: list[tuple[str, ...]],
    ) -> None:
        self.app = app
        self.pilot = pilot
        self._clients = clients
        self.notifications = notifications
        self.spawned_commands = spawned_commands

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

    def status_text(self) -> str:
        return _static_text(self.explorer.query_one("#status-line", Static))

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


async def _settle(turns: int = 8) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


@asynccontextmanager
async def _mount(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    routes: dict[str, _JsonRoute],
    *,
    startup_config: StartupConfig | None = None,
    read_only: bool = False,
    kubectl_available: bool = True,
    forwarding_line: bytes = b"Forwarding from 127.0.0.1:43210 -> 8080\n",
) -> AsyncGenerator[_Mounted]:
    clients: list[FakeKubeClient] = []

    def _build_client(
        context: str, config_file: str | None = None, *, reusable: bool = False
    ) -> FakeKubeClient:
        client = FakeKubeClient(
            context=context, config_file=config_file, reusable=reusable, json_routes=routes
        )
        clients.append(client)
        return client

    monkeypatch.setattr("kuno.app.KubeClient", _build_client)
    monkeypatch.setattr(
        "kuno.k8s.kubectl.shutil.which",
        lambda exe: "/usr/bin/kubectl" if kubectl_available and exe == "kubectl" else None,
    )

    spawned_commands: list[tuple[str, ...]] = []

    async def _fake_spawn(*cmd: str, **_kwargs: object) -> _FakeProcess:
        spawned_commands.append(cmd)
        return _FakeProcess([forwarding_line])

    cfg = (
        StartupConfig(context="prod", namespace="payments", read_only=read_only)
        if startup_config is None
        else startup_config
    )
    app = KunoApp(cfg, KunoConfig(path=tmp_path / "config.toml"), show_splash=False)
    monkeypatch.setattr(app.port_forwards, "_spawn_fn", _fake_spawn)

    notifications: list[tuple[str, str]] = []

    def record(
        message: object,
        *,
        severity: str = "information",
        title: str = "",
        timeout: float | None = None,
        markup: bool = True,
    ) -> None:
        del title, timeout, markup
        notifications.append((str(message), severity))

    monkeypatch.setattr(app, "notify", record)
    async with app.run_test(size=(118, 36)) as pilot:
        await pilot.pause()
        await _settle()
        yield _Mounted(app, pilot, clients, notifications, spawned_commands)


def _record_suspend(monkeypatch: pytest.MonkeyPatch, app: KunoApp) -> list[str]:
    events: list[str] = []

    @contextmanager
    def _fake_suspend() -> Generator[None]:
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    monkeypatch.setattr(app, "suspend", _fake_suspend)
    return events


# --- 1. --kubeconfig end-to-end ---------------------------------------------------


def _write_kubeconfig(tmp_path: Path, name: str = "custom-kubeconfig.yaml") -> Path:
    path = tmp_path / name
    path.write_text(_CUSTOM_KUBECONFIG, encoding="utf-8")
    return path


async def test_kubeconfig_override_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    custom_kc = _write_kubeconfig(tmp_path)
    routes: dict[str, _JsonRoute] = {
        "/api/v1/namespaces/custom-ns/pods": _list(_pod("custom-pod")),
        "/apis/metrics.k8s.io/v1beta1/namespaces/custom-ns/pods": _list(),
        _NAMESPACES: _list(),
    }
    startup = StartupConfig(kubeconfig=str(custom_kc))
    async with _mount(monkeypatch, tmp_path, routes, startup_config=startup) as mounted:
        assert mounted.app.resolved_startup_config is not None
        assert mounted.app.resolved_startup_config.context == "custom-ctx"
        assert mounted.app.resolved_startup_config.namespace == "custom-ns"
        assert mounted.app.resolved_startup_config.kubeconfig == str(custom_kc)
        assert mounted.app.available_contexts == ["backup-ctx", "custom-ctx"]
        assert mounted.app.client("custom-ctx").config_file == str(custom_kc)

        mounted.explorer.execute_command(":contexts")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.CONTEXTS
        assert mounted.names() == ["backup-ctx", "custom-ctx"]


# --- 2-9. Shell (s / :shell / :exec) ----------------------------------------------


async def test_shell_single_container_pod_runs_exec_inside_suspend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kc_path = str(_write_kubeconfig(tmp_path, "kc.yaml"))
    routes: dict[str, _JsonRoute] = {
        "/api/v1/namespaces/custom-ns/pods": _list(
            _pod("web-0", namespace="custom-ns", containers=("app",))
        ),
        "/apis/metrics.k8s.io/v1beta1/namespaces/custom-ns/pods": _list(),
        _NAMESPACES: _list(),
    }
    exec_calls: list[list[str]] = []

    def _fake_exec(cmd: list[str]) -> int:
        exec_calls.append(list(cmd))
        return 0

    monkeypatch.setattr("kuno.ui.explorer.run_exec_session", _fake_exec)
    startup = StartupConfig(context="custom-ctx", namespace="custom-ns", kubeconfig=kc_path)
    async with _mount(monkeypatch, tmp_path, routes, startup_config=startup) as mounted:
        suspend_events = _record_suspend(monkeypatch, mounted.app)
        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()

        assert suspend_events == ["enter", "exit"]
        assert len(exec_calls) == 1
        cmd = exec_calls[0]
        assert cmd[:8] == [
            "/usr/bin/kubectl",
            "--kubeconfig",
            kc_path,
            "--context",
            "custom-ctx",
            "-n",
            "custom-ns",
            "exec",
        ]
        assert cmd[8:13] == ["-it", "web-0", "-c", "app", "--"]


async def test_shell_multi_container_picker_select_and_escape_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    routes[_PODS] = _list(_pod("multi-0", containers=("app", "sidecar"), ephemeral=("debug",)))
    exec_calls: list[list[str]] = []
    monkeypatch.setattr(
        "kuno.ui.explorer.run_exec_session", lambda cmd: exec_calls.append(list(cmd)) or 0
    )

    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        suspend_events = _record_suspend(monkeypatch, mounted.app)

        # Pick second container
        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()
        assert isinstance(mounted.app.screen, ContainerPickerScreen)
        await mounted.pilot.press("j")
        await mounted.pilot.press("enter")
        await _settle()
        await mounted.pilot.pause()

        assert suspend_events == ["enter", "exit"]
        assert len(exec_calls) == 1
        assert "-c" in exec_calls[0]
        assert exec_calls[0][exec_calls[0].index("-c") + 1] == "sidecar"

        # Escape cancels without calling exec or suspend
        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()
        assert isinstance(mounted.app.screen, ContainerPickerScreen)
        await mounted.pilot.press("escape")
        await _settle()
        await mounted.pilot.pause()
        assert len(exec_calls) == 1
        assert len(suspend_events) == 2


async def test_shell_from_containers_view(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    routes = _base_routes()
    routes[_PODS] = _list(_pod("multi-0", containers=("app", "sidecar")))
    exec_calls: list[list[str]] = []
    monkeypatch.setattr(
        "kuno.ui.explorer.run_exec_session", lambda cmd: exec_calls.append(list(cmd)) or 0
    )

    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        _record_suspend(monkeypatch, mounted.app)
        await mounted.pilot.press("enter")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.CONTAINERS

        mounted.select_name("sidecar")
        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()

        assert len(exec_calls) == 1
        assert exec_calls[0][exec_calls[0].index("exec") + 2] == "multi-0"
        assert exec_calls[0][exec_calls[0].index("-c") + 1] == "sidecar"


async def test_shell_blocked_in_readonly_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    exec_calls: list[list[str]] = []
    monkeypatch.setattr(
        "kuno.ui.explorer.run_exec_session", lambda cmd: exec_calls.append(list(cmd)) or 0
    )

    async with _mount(monkeypatch, tmp_path, _base_routes(), read_only=True) as mounted:
        suspend_events = _record_suspend(monkeypatch, mounted.app)
        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()

        assert suspend_events == []
        assert exec_calls == []
        assert ("Read-only mode: shell is disabled", "warning") in mounted.notifications


async def test_shell_missing_kubectl_notifies_before_suspend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    exec_calls: list[list[str]] = []
    monkeypatch.setattr(
        "kuno.ui.explorer.run_exec_session", lambda cmd: exec_calls.append(list(cmd)) or 0
    )

    async with _mount(monkeypatch, tmp_path, _base_routes(), kubectl_available=False) as mounted:
        suspend_events = _record_suspend(monkeypatch, mounted.app)
        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()

        assert suspend_events == []
        assert exec_calls == []
        assert any(
            sev == "error" and "kubectl not found" in msg for msg, sev in mounted.notifications
        )


async def test_shell_nonzero_exit_warns_and_refreshes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("kuno.ui.explorer.run_exec_session", lambda _cmd: 130)

    async with _mount(monkeypatch, tmp_path, _base_routes()) as mounted:
        _record_suspend(monkeypatch, mounted.app)
        calls_before = len(mounted.client.calls)
        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()

        assert ("Shell exited with code 130", "warning") in mounted.notifications
        assert len(mounted.client.calls) > calls_before


async def test_shell_and_exec_commands_trigger_shell_flow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    exec_calls: list[list[str]] = []
    monkeypatch.setattr(
        "kuno.ui.explorer.run_exec_session", lambda cmd: exec_calls.append(list(cmd)) or 0
    )

    async with _mount(monkeypatch, tmp_path, _base_routes()) as mounted:
        _record_suspend(monkeypatch, mounted.app)
        mounted.explorer.execute_command(":shell")
        await _settle()
        await mounted.pilot.pause()
        mounted.explorer.execute_command(":exec")
        await _settle()
        await mounted.pilot.pause()

        assert len(exec_calls) == 2


async def test_s_on_cronjobs_and_argocd_not_hijacked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path, _base_routes()) as mounted:
        mounted.explorer.execute_command(":cronjobs")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.CRONJOBS

        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()
        assert isinstance(mounted.app.screen, ConfirmActionScreen)
        assert mounted.app.screen._title == "Suspend cronjob/nightly"
        await mounted.pilot.press("n")
        await _settle()

    installed = {ep.name for ep in entry_points(group=ENTRY_POINT_GROUP)}
    if "argocd" not in installed:
        if os.environ.get("KUNO_REQUIRE_EXTRAS") == "1":
            pytest.fail("argocd extra not installed")
        return

    load_extras(force=True)
    app_raw: dict[str, object] = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {
            "name": "payments-app",
            "namespace": "payments",
            "creationTimestamp": _CREATED,
        },
        "spec": {
            "project": "default",
            "source": {
                "repoURL": "https://git.example/repo.git",
                "targetRevision": "HEAD",
                "path": "manifests",
            },
            "destination": {"server": "https://kubernetes.default.svc", "namespace": "payments"},
        },
        "status": {"sync": {"status": "OutOfSync"}, "health": {"status": "Healthy"}},
    }
    routes = _base_routes()
    routes["/apis/argoproj.io/v1alpha1/namespaces/payments/applications"] = _list(app_raw)
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        mounted.explorer.execute_command(":applications")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view == "argocd:applications"
        await mounted.pilot.press("s")
        await _settle()
        await mounted.pilot.pause()
        assert isinstance(mounted.app.screen, ConfirmActionScreen)
        assert mounted.app.screen._title == "Sync Application"


# --- 10-13. Port-forward (F / :pf / ctrl+d / unmount) ----------------------------


async def test_port_forward_pod_and_service_including_readonly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path, _base_routes(), read_only=True) as mounted:
        # On PodRow in [RO] mode
        await mounted.pilot.press("F")
        await _settle()
        await mounted.pilot.pause()
        assert isinstance(mounted.app.screen, PortForwardScreen)
        hint = _static_text(mounted.app.screen.query_one("#pf-hint", Static))
        assert "8080/TCP (http)" in hint
        assert mounted.app.screen.query_one("#pf-remote-port", Input).value == "8080"

        await mounted.pilot.press("enter")
        await _settle()
        await mounted.pilot.pause()

        assert mounted.app.port_forwards.active_count() == 1
        assert "pf: 1" in mounted.status_text()
        assert any(
            sev == "information"
            and "Forwarding 127.0.0.1:43210 -> pod/api-0:8080 (:pf to manage)" in msg
            for msg, sev in mounted.notifications
        )

        # On ServiceRow in [RO] mode
        mounted.explorer.execute_command(":svc")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.SERVICES

        await mounted.pilot.press("F")
        await _settle()
        await mounted.pilot.pause()
        assert isinstance(mounted.app.screen, PortForwardScreen)
        await mounted.pilot.press("enter")
        await _settle()
        await mounted.pilot.pause()

        assert mounted.app.port_forwards.active_count() == 2
        assert "pf: 2" in mounted.status_text()
        assert len(mounted.spawned_commands) == 2


async def test_port_forward_missing_kubectl_notifies_before_modal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path, _base_routes(), kubectl_available=False) as mounted:
        await mounted.pilot.press("F")
        await _settle()
        await mounted.pilot.pause()

        assert isinstance(mounted.app.screen, ExplorerScreen)
        assert any(
            sev == "error" and "kubectl not found" in msg for msg, sev in mounted.notifications
        )


async def test_port_forwards_view_info_and_stop_in_readonly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path, _base_routes(), read_only=True) as mounted:
        await mounted.pilot.press("F")
        await _settle()
        await mounted.pilot.pause()
        await mounted.pilot.press("enter")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.app.port_forwards.active_count() == 1

        mounted.explorer.execute_command(":pf")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.PORTFORWARDS
        assert mounted.names() == ["pod/api-0"]
        assert _cell_text(mounted.table.get_cell_at(Coordinate(0, 2))) == "43210 -> 8080"

        # Open info panel and verify PortForwardRow fields
        await mounted.pilot.press("i")
        await _settle()
        info_text = _static_text(mounted.explorer.query_one("#pod-info", Static))
        assert "portforward/pod/api-0" in info_text
        assert "prod" in info_text
        assert "127.0.0.1" in info_text
        assert "43210" in info_text
        assert "8080" in info_text
        assert "Active" in info_text

        # Stop tunnel with ctrl+d even in [RO] mode
        await mounted.pilot.press("ctrl+d")
        await _settle()
        await mounted.pilot.pause()

        assert mounted.app.port_forwards.active_count() == 0
        assert mounted.names() == []
        assert "pf:" not in mounted.status_text()
        assert any(
            sev == "information" and "Stopped port-forward pod/api-0" in msg
            for msg, sev in mounted.notifications
        )


async def test_unmount_stops_all_port_forwards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stopped = False
    async with _mount(monkeypatch, tmp_path, _base_routes()) as mounted:
        await mounted.pilot.press("F")
        await _settle()
        await mounted.pilot.pause()
        await mounted.pilot.press("enter")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.app.port_forwards.active_count() == 1

        original_stop_all = mounted.app.port_forwards.stop_all

        async def _spy_stop_all() -> None:
            nonlocal stopped
            stopped = True
            await original_stop_all()

        monkeypatch.setattr(mounted.app.port_forwards, "stop_all", _spy_stop_all)

    assert stopped is True
