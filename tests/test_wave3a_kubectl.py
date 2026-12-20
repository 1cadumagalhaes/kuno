"""Unit and lifecycle tests for ``kuno.k8s.kubectl``."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from kuno.config import KunoConfig, merge_startup_config
from kuno.k8s.kubeconfig import IN_CLUSTER_CONTEXT
from kuno.k8s.kubectl import (
    DEFAULT_SHELL_COMMAND,
    KubectlNotFoundError,
    PortForwardError,
    PortForwardManager,
    build_exec_command,
    build_port_forward_command,
    extract_target_ports,
    find_kubectl,
    kubectl_base_args,
    parse_forwarding_line,
    run_exec_session,
)
from kuno.models import PortSpec, StartupConfig


def _is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _write_dummy_kubectl(
    tmp_path: Path,
    *,
    name: str = "dummy-kubectl",
    body: str,
) -> Path:
    script = tmp_path / name
    script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_find_kubectl_found_and_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_bin = tmp_path / "kubectl"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    monkeypatch.setattr(
        "kuno.k8s.kubectl.shutil.which", lambda exe: str(fake_bin) if exe == "kubectl" else None
    )
    assert find_kubectl("shell") == str(fake_bin)

    with pytest.raises(KubectlNotFoundError, match="port-forward"):
        find_kubectl("port-forward", executable="missing-kubectl")


def test_kubectl_base_args_expands_tilde_skips_in_cluster_and_blanks() -> None:
    args = kubectl_base_args(
        context="prod-ctx",
        namespace="payments",
        kubeconfig="~/custom/kubeconfig.yaml",
        executable="/usr/local/bin/kubectl",
    )
    assert args == [
        "/usr/local/bin/kubectl",
        "--kubeconfig",
        str(Path("~/custom/kubeconfig.yaml").expanduser()),
        "--context",
        "prod-ctx",
        "-n",
        "payments",
    ]

    in_cluster_args = kubectl_base_args(
        context=IN_CLUSTER_CONTEXT,
        namespace="   ",
        kubeconfig="",
    )
    assert in_cluster_args == ["kubectl"]

    blank_args = kubectl_base_args(context=None, namespace=None, kubeconfig="  ")
    assert blank_args == ["kubectl"]


def test_build_exec_command_variants() -> None:
    cmd_with_container = build_exec_command(
        context="dev",
        namespace="api",
        pod="web-0",
        container="app",
        kubeconfig="~/.kube/dev",
        executable="/bin/kubectl",
    )
    assert cmd_with_container == [
        "/bin/kubectl",
        "--kubeconfig",
        str(Path("~/.kube/dev").expanduser()),
        "--context",
        "dev",
        "-n",
        "api",
        "exec",
        "-it",
        "web-0",
        "-c",
        "app",
        "--",
        *DEFAULT_SHELL_COMMAND,
    ]

    cmd_without_container = build_exec_command(
        context=IN_CLUSTER_CONTEXT,
        namespace="default",
        pod="worker-1",
        container="  ",
        kubeconfig=None,
        shell_command=("/bin/ash", "-l"),
        executable="kubectl",
    )
    assert cmd_without_container == [
        "kubectl",
        "-n",
        "default",
        "exec",
        "-it",
        "worker-1",
        "--",
        "/bin/ash",
        "-l",
    ]


def test_run_exec_session_returns_exit_code_and_forwards_env(tmp_path: Path) -> None:
    marker = tmp_path / "env_value.txt"
    code = (
        "import os, pathlib, sys; "
        f"pathlib.Path({str(marker)!r}).write_text("
        "os.environ.get('KUNO_EXEC_TEST', ''), encoding='utf-8'); "
        "sys.exit(7)"
    )
    rc = run_exec_session(
        [sys.executable, "-c", code],
        env={**os.environ, "KUNO_EXEC_TEST": "forwarded-ok"},
    )
    assert rc == 7
    assert marker.read_text(encoding="utf-8") == "forwarded-ok"


def test_extract_target_ports_pod_and_service_defensive() -> None:
    pod_raw: dict[str, object] = {
        "spec": {
            "containers": [
                {
                    "name": "sidecar",
                    "ports": [
                        {"containerPort": 9090, "protocol": "tcp", "name": "metrics"},
                        {"containerPort": 8080, "name": ""},
                        {"containerPort": True},
                        {"containerPort": 0},
                        {"containerPort": 70000},
                        {"containerPort": "8080"},
                        "invalid",
                    ],
                },
                {
                    "name": "app",
                    "ports": [
                        {"containerPort": 8080, "protocol": "TCP", "name": "http"},
                        {"containerPort": 53, "protocol": "udp", "name": "dns"},
                    ],
                },
                "not-a-dict",
            ]
        }
    }
    pod_ports = extract_target_ports(pod_raw, target_kind="pod")
    assert pod_ports == (
        PortSpec(port=53, protocol="UDP", name="dns", container="app"),
        PortSpec(port=8080, protocol="TCP", name="http", container="sidecar"),
        PortSpec(port=9090, protocol="TCP", name="metrics", container="sidecar"),
    )

    svc_raw: dict[str, object] = {
        "spec": {
            "ports": [
                {"port": 443, "protocol": "TCP", "name": "https"},
                {"port": 80, "name": "http"},
                {"port": 80, "protocol": "TCP", "name": "ignored-dup"},
                {"port": False},
                {"port": -1},
            ]
        }
    }
    svc_ports = extract_target_ports(svc_raw, target_kind="service")
    assert svc_ports == (
        PortSpec(port=80, protocol="TCP", name="http", container=""),
        PortSpec(port=443, protocol="TCP", name="https", container=""),
    )

    assert extract_target_ports(None, target_kind="pod") == ()
    assert extract_target_ports({"spec": "bad"}, target_kind="service") == ()
    assert extract_target_ports({"spec": {"containers": "bad"}}, target_kind="pod") == ()


def test_build_port_forward_command_valid_and_validation_errors() -> None:
    cmd = build_port_forward_command(
        context="prod",
        namespace="web",
        target="svc/api",
        local_port=0,
        remote_port=8443,
        address="::1",
        kubeconfig="~/.kube/prod",
        executable="/usr/bin/kubectl",
    )
    assert cmd == [
        "/usr/bin/kubectl",
        "--kubeconfig",
        str(Path("~/.kube/prod").expanduser()),
        "--context",
        "prod",
        "-n",
        "web",
        "port-forward",
        "--address",
        "::1",
        "svc/api",
        "0:8443",
    ]

    invalid_cases: list[tuple[str, int, int, str, str]] = [
        ("   ", 8080, 80, "127.0.0.1", "target"),
        ("pod/a", 8080, 80, "", "address"),
        ("pod/a", 8080, 80, "127.0.0.1 0.0.0.0", "address"),
        ("pod/a", -1, 80, "127.0.0.1", "Local port"),
        ("pod/a", 65536, 80, "127.0.0.1", "Local port"),
        ("pod/a", True, 80, "127.0.0.1", "Local port"),
        ("pod/a", 8080, 0, "127.0.0.1", "Remote port"),
        ("pod/a", 8080, 65536, "127.0.0.1", "Remote port"),
        ("pod/a", 8080, False, "127.0.0.1", "Remote port"),
    ]
    for target, local_port, remote_port, address, pattern in invalid_cases:
        with pytest.raises(ValueError, match=pattern):
            build_port_forward_command(
                context="dev",
                namespace="default",
                target=target,
                local_port=local_port,
                remote_port=remote_port,
                address=address,
                executable="kubectl",
            )


def test_parse_forwarding_line_ipv4_ipv6_and_invalid() -> None:
    assert parse_forwarding_line("Forwarding from 127.0.0.1:54321 -> 8080\n") == (
        "127.0.0.1",
        54321,
        8080,
    )
    assert parse_forwarding_line("Forwarding from [::1]:54321 -> 8080") == (
        "::1",
        54321,
        8080,
    )
    assert parse_forwarding_line("Handling connection for 54321") is None
    assert parse_forwarding_line("Forwarding from 127.0.0.1:0 -> 8080") is None
    assert parse_forwarding_line("Forwarding from 127.0.0.1:65536 -> 8080") is None
    assert parse_forwarding_line("Forwarding from 127.0.0.1:54321 -> 70000") is None


def test_merge_startup_config_preserves_kubeconfig_and_normalizes_blanks(tmp_path: Path) -> None:
    config = KunoConfig(
        path=tmp_path / "config.toml",
        default_context="cfg-ctx",
        default_namespace="cfg-ns",
    )

    merged_with_kc = merge_startup_config(
        config,
        StartupConfig(context=" ", namespace="", kubeconfig="/etc/kube/config"),
    )
    assert merged_with_kc.context == "cfg-ctx"
    assert merged_with_kc.namespace == "cfg-ns"
    assert merged_with_kc.kubeconfig == "/etc/kube/config"

    merged_blank_kc = merge_startup_config(
        config,
        StartupConfig(context="cli-ctx", namespace="cli-ns", kubeconfig="   "),
    )
    assert merged_blank_kc.context == "cli-ctx"
    assert merged_blank_kc.namespace == "cli-ns"
    assert merged_blank_kc.kubeconfig is None


async def test_port_forward_manager_auto_port_and_stop(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    script = _write_dummy_kubectl(
        tmp_path,
        body=f"""
import os, pathlib, signal, sys, time
pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
print("Forwarding from 127.0.0.1:43210 -> 8080", flush=True)
while True:
    time.sleep(0.05)
""",
    )
    changes = 0

    def on_change() -> None:
        nonlocal changes
        changes += 1

    manager = PortForwardManager(on_change=on_change, executable=str(script))
    try:
        row = await manager.start(
            context="dev",
            namespace="default",
            target="pod/web",
            local_port=0,
            remote_port=8080,
        )
        assert row.status == "Active"
        assert row.local_port == 43210
        assert row.remote_port == 8080
        assert row.address == "127.0.0.1"
        assert manager.active_count() == 1
        assert changes >= 1

        pid = int(pid_file.read_text(encoding="utf-8"))
        assert _is_pid_alive(pid)

        assert await manager.stop(row.tunnel_id) is True
        assert await manager.stop(row.tunnel_id) is False
        assert manager.rows() == []
        assert manager.active_count() == 0
        assert not _is_pid_alive(pid)
    finally:
        await manager.stop_all()


async def test_port_forward_manager_startup_failure(tmp_path: Path) -> None:
    script = _write_dummy_kubectl(
        tmp_path,
        body="""
import sys
print("Error from server (NotFound): pods \\"missing\\" not found", file=sys.stderr, flush=True)
sys.exit(1)
""",
    )
    manager = PortForwardManager(executable=str(script))
    try:
        with pytest.raises(PortForwardError, match="NotFound"):
            await manager.start(
                context="dev",
                namespace="default",
                target="pod/missing",
                local_port=8080,
                remote_port=8080,
            )
        assert manager.rows() == []
        assert manager.active_count() == 0
    finally:
        await manager.stop_all()


async def test_port_forward_manager_post_ready_crash(tmp_path: Path) -> None:
    script = _write_dummy_kubectl(
        tmp_path,
        body="""
import sys, time
print("Forwarding from 127.0.0.1:45678 -> 8080", flush=True)
time.sleep(0.1)
print("lost connection to pod", file=sys.stderr, flush=True)
sys.exit(2)
""",
    )
    errored = asyncio.Event()

    def on_change() -> None:
        if manager.rows() and manager.rows()[0].status == "Error":
            errored.set()

    manager = PortForwardManager(on_change=on_change, executable=str(script))
    try:
        row = await manager.start(
            context="dev",
            namespace="default",
            target="pod/flaky",
            local_port=0,
            remote_port=8080,
        )
        assert row.status == "Active"

        await asyncio.wait_for(errored.wait(), timeout=3.0)
        crashed = manager.rows()[0]
        assert crashed.error == "lost connection to pod"
        assert manager.active_count() == 0
    finally:
        await manager.stop_all()


async def test_port_forward_manager_timeout_stays_starting_and_callback_error_safe(
    tmp_path: Path,
) -> None:
    script = _write_dummy_kubectl(
        tmp_path,
        body="""
import signal, sys, time
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
time.sleep(0.15)
print("Forwarding from 127.0.0.1:41111 -> 8080", flush=True)
while True:
    time.sleep(0.05)
""",
    )
    active_event = asyncio.Event()

    def broken_callback() -> None:
        raise RuntimeError("boom in callback")

    manager = PortForwardManager(on_change=broken_callback, executable=str(script))
    try:
        row = await manager.start(
            context="dev",
            namespace="default",
            target="pod/slow",
            local_port=0,
            remote_port=8080,
            ready_timeout=0.05,
        )
        assert row.status == "Starting"
        assert manager.active_count() == 1

        def on_change() -> None:
            if manager.rows() and manager.rows()[0].status == "Active":
                active_event.set()

        manager.set_on_change(on_change)
        if not (manager.rows() and manager.rows()[0].status == "Active"):
            await asyncio.wait_for(active_event.wait(), timeout=3.0)
        assert manager.rows()[0].local_port == 41111
        assert manager.active_count() == 1
    finally:
        await manager.stop_all()


async def test_port_forward_manager_stop_all_kills_all_children(tmp_path: Path) -> None:
    pid_dir = tmp_path / "pids"
    pid_dir.mkdir()
    script = _write_dummy_kubectl(
        tmp_path,
        body=f"""
import os, pathlib, signal, sys, time
pid_dir = pathlib.Path({str(pid_dir)!r})
(pid_dir / f"{{os.getpid()}}.pid").write_text(str(os.getpid()), encoding="utf-8")
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
print("Forwarding from [::1]:49152 -> 80", flush=True)
while True:
    time.sleep(0.05)
""",
    )
    manager = PortForwardManager(executable=str(script))
    try:
        row1 = await manager.start(
            context="dev",
            namespace="default",
            target="svc/one",
            local_port=0,
            remote_port=80,
            address="::1",
        )
        row2 = await manager.start(
            context="dev",
            namespace="default",
            target="svc/two",
            local_port=0,
            remote_port=80,
            address="::1",
        )
        assert row1.address == "::1"
        assert row2.local_port == 49152
        assert manager.active_count() == 2

        pids = [int(p.read_text(encoding="utf-8")) for p in pid_dir.glob("*.pid")]
        assert len(pids) == 2
        assert all(_is_pid_alive(pid) for pid in pids)

        await manager.stop_all()
        await manager.stop_all()
        assert manager.rows() == []
        assert manager.active_count() == 0
        assert all(not _is_pid_alive(pid) for pid in pids)
    finally:
        await manager.stop_all()
