"""Pure, Textual-free kubectl exec and port-forward helpers."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from kuno.k8s.kubeconfig import IN_CLUSTER_CONTEXT
from kuno.models import PortForwardRow, PortSpec

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

logger = logging.getLogger(__name__)

DEFAULT_SHELL_COMMAND: tuple[str, ...] = (
    "sh",
    "-c",
    "command -v bash >/dev/null 2>&1 && exec bash || exec sh",
)

_STDERR_TAIL_BYTES = 4096
_STOP_TIMEOUT_SECONDS = 2.0
_FORWARDING_LINE_RE = re.compile(
    r"^\s*Forwarding from (?:\[([^\]]+)\]|([^\s:]+)):(\d+)\s*->\s*(\d+)\s*$"
)


class KubectlNotFoundError(RuntimeError):
    """Raised when the ``kubectl`` binary cannot be found in ``PATH``."""


class PortForwardError(RuntimeError):
    """Raised when a ``kubectl port-forward`` session fails to start."""


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def find_kubectl(feature: str = "this action", *, executable: str = "kubectl") -> str:
    """Resolve ``executable`` in ``PATH`` or raise :class:`KubectlNotFoundError`."""
    resolved = shutil.which(executable)
    if resolved is None:
        raise KubectlNotFoundError(f"kubectl not found in PATH; install kubectl to use {feature}")
    return resolved


def kubectl_base_args(
    *,
    context: str | None,
    namespace: str | None,
    kubeconfig: str | None,
    executable: str = "kubectl",
) -> list[str]:
    """Build leading ``kubectl`` flags for kubeconfig, context, and namespace."""
    args: list[str] = [executable]
    clean_kubeconfig = _clean_text(kubeconfig)
    if clean_kubeconfig is not None:
        args.extend(["--kubeconfig", str(Path(clean_kubeconfig).expanduser())])
    clean_context = _clean_text(context)
    if clean_context is not None and clean_context != IN_CLUSTER_CONTEXT:
        args.extend(["--context", clean_context])
    clean_namespace = _clean_text(namespace)
    if clean_namespace is not None:
        args.extend(["-n", clean_namespace])
    return args


def build_exec_command(
    *,
    context: str,
    namespace: str,
    pod: str,
    container: str | None = None,
    kubeconfig: str | None = None,
    shell_command: Sequence[str] = DEFAULT_SHELL_COMMAND,
    executable: str | None = None,
) -> list[str]:
    """Build a ``kubectl exec -it`` command for an interactive container shell."""
    exe = executable if executable is not None else find_kubectl("shell")
    command = kubectl_base_args(
        context=context,
        namespace=namespace,
        kubeconfig=kubeconfig,
        executable=exe,
    )
    command.extend(["exec", "-it", pod])
    clean_container = _clean_text(container)
    if clean_container is not None:
        command.extend(["-c", clean_container])
    command.extend(["--", *shell_command])
    return command


def run_exec_session(command: Sequence[str], *, env: Mapping[str, str] | None = None) -> int:
    """Execute a prepared ``kubectl exec`` command synchronously and return its exit code."""
    completed = subprocess.run(  # noqa: S603
        list(command),
        check=False,
        env=None if env is None else dict(env),
    )
    return completed.returncode


def _parse_port_entry(entry: object, *, port_key: str, container: str) -> PortSpec | None:
    if not isinstance(entry, Mapping):
        return None
    mapping = cast("Mapping[str, object]", entry)
    port_value = mapping.get(port_key)
    if isinstance(port_value, bool) or not isinstance(port_value, int):
        return None
    if not (1 <= port_value <= 65535):
        return None
    raw_protocol = mapping.get("protocol")
    protocol = (
        raw_protocol.strip().upper()
        if isinstance(raw_protocol, str) and raw_protocol.strip()
        else "TCP"
    )
    raw_name = mapping.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else ""
    return PortSpec(port=port_value, protocol=protocol, name=name, container=container)


def _iter_pod_ports(spec: Mapping[str, object]) -> Iterator[PortSpec]:
    containers = spec.get("containers")
    if not isinstance(containers, Sequence) or isinstance(containers, str | bytes):
        return
    for item in containers:
        if not isinstance(item, Mapping):
            continue
        container_map = cast("Mapping[str, object]", item)
        raw_container = container_map.get("name")
        container_name = (
            raw_container.strip()
            if isinstance(raw_container, str) and raw_container.strip()
            else ""
        )
        ports = container_map.get("ports")
        if not isinstance(ports, Sequence) or isinstance(ports, str | bytes):
            continue
        for entry in ports:
            parsed = _parse_port_entry(entry, port_key="containerPort", container=container_name)
            if parsed is not None:
                yield parsed


def _iter_service_ports(spec: Mapping[str, object]) -> Iterator[PortSpec]:
    ports = spec.get("ports")
    if not isinstance(ports, Sequence) or isinstance(ports, str | bytes):
        return
    for entry in ports:
        parsed = _parse_port_entry(entry, port_key="port", container="")
        if parsed is not None:
            yield parsed


def extract_target_ports(
    raw: Mapping[str, object] | None,
    *,
    target_kind: Literal["pod", "service"],
) -> tuple[PortSpec, ...]:
    """Extract sorted, deduplicated :class:`PortSpec` entries from a Pod or Service manifest."""
    if not isinstance(raw, Mapping):
        return ()
    raw_spec = raw.get("spec")
    if not isinstance(raw_spec, Mapping):
        return ()
    spec = cast("Mapping[str, object]", raw_spec)
    candidates = _iter_pod_ports(spec) if target_kind == "pod" else _iter_service_ports(spec)
    deduped: dict[tuple[int, str], PortSpec] = {}
    for candidate in candidates:
        key = (candidate.port, candidate.protocol)
        existing = deduped.get(key)
        if existing is None:
            deduped[key] = candidate
        else:
            deduped[key] = PortSpec(
                port=candidate.port,
                protocol=candidate.protocol,
                name=existing.name or candidate.name,
                container=existing.container or candidate.container,
            )
    return tuple(
        sorted(deduped.values(), key=lambda port_spec: (port_spec.port, port_spec.protocol))
    )


def build_port_forward_command(
    *,
    context: str,
    namespace: str,
    target: str,
    local_port: int,
    remote_port: int,
    address: str = "127.0.0.1",
    kubeconfig: str | None = None,
    executable: str | None = None,
) -> list[str]:
    """Validate inputs and build a ``kubectl port-forward`` command."""
    clean_target = target.strip()
    if not clean_target:
        raise ValueError("Port-forward target must not be empty")
    if not address.strip() or any(ch.isspace() for ch in address):
        raise ValueError("Port-forward address must be non-empty and contain no whitespace")
    if isinstance(local_port, bool) or not (0 <= local_port <= 65535):
        raise ValueError("Local port must be an integer between 0 and 65535")
    if isinstance(remote_port, bool) or not (1 <= remote_port <= 65535):
        raise ValueError("Remote port must be an integer between 1 and 65535")

    exe = executable if executable is not None else find_kubectl("port-forward")
    command = kubectl_base_args(
        context=context,
        namespace=namespace,
        kubeconfig=kubeconfig,
        executable=exe,
    )
    command.extend(
        ["port-forward", "--address", address, clean_target, f"{local_port}:{remote_port}"]
    )
    return command


def parse_forwarding_line(line: str) -> tuple[str, int, int] | None:
    """Parse ``Forwarding from <addr>:<local> -> <remote>`` into ``(addr, local, remote)``."""
    match = _FORWARDING_LINE_RE.match(line)
    if match is None:
        return None
    raw_address = match.group(1) if match.group(1) is not None else match.group(2)
    address = raw_address.strip() if isinstance(raw_address, str) else ""
    if not address or any(ch.isspace() for ch in address):
        return None
    local_port = int(match.group(3))
    remote_port = int(match.group(4))
    if not (1 <= local_port <= 65535 and 1 <= remote_port <= 65535):
        return None
    return (address, local_port, remote_port)


@dataclass(slots=True)
class _TunnelEntry:
    tunnel_id: str
    name: str
    context: str
    namespace: str
    address: str
    local_port: int
    remote_port: int
    status: str
    started_at: float
    process: asyncio.subprocess.Process
    ready_event: asyncio.Event
    error: str = ""
    became_active: bool = False
    stopping: bool = False
    stdout_task: asyncio.Task[None] | None = None
    wait_task: asyncio.Task[None] | None = None

    def to_row(self) -> PortForwardRow:
        age = max(0, int(time.monotonic() - self.started_at))
        return PortForwardRow(
            tunnel_id=self.tunnel_id,
            name=self.name,
            context=self.context,
            address=self.address,
            local_port=self.local_port,
            remote_port=self.remote_port,
            status=self.status,
            age_seconds=age,
            error=self.error,
            namespace=self.namespace,
        )


class PortForwardManager:
    """Manage background ``kubectl port-forward`` subprocesses."""

    def __init__(
        self,
        on_change: Callable[[], None] | None = None,
        *,
        executable: str | None = None,
        spawn_fn: Callable[..., Awaitable[asyncio.subprocess.Process]] | None = None,
    ) -> None:
        self._on_change = on_change
        self._executable = executable
        self._spawn_fn: Callable[..., Awaitable[asyncio.subprocess.Process]] = (
            spawn_fn if spawn_fn is not None else asyncio.create_subprocess_exec
        )
        self._entries: dict[str, _TunnelEntry] = {}

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        """Replace the change-notification callback."""
        self._on_change = callback

    def _notify(self) -> None:
        callback = self._on_change
        if callback is None:
            return
        try:
            callback()
        except Exception:
            logger.exception("PortForwardManager on_change callback raised")

    async def _read_stdout(self, entry: _TunnelEntry) -> None:
        stdout = entry.process.stdout
        if stdout is None:
            return
        matched = False
        while True:
            raw_line = await stdout.readline()
            if not raw_line:
                break
            if matched:
                continue
            parsed = parse_forwarding_line(raw_line.decode("utf-8", errors="replace"))
            if parsed is None:
                continue
            address, local_port, _remote_port = parsed
            entry.address = address
            entry.local_port = local_port
            entry.status = "Active"
            entry.became_active = True
            entry.ready_event.set()
            matched = True
            self._notify()

    async def _watch_exit(self, entry: _TunnelEntry) -> None:
        tail = bytearray()
        stderr = entry.process.stderr
        if stderr is not None:
            while True:
                chunk = await stderr.read(1024)
                if not chunk:
                    break
                tail.extend(chunk)
                if len(tail) > _STDERR_TAIL_BYTES:
                    del tail[: len(tail) - _STDERR_TAIL_BYTES]
        code = await entry.process.wait()
        if entry.stopping:
            entry.ready_event.set()
            return
        stderr_text = tail.decode("utf-8", errors="replace")
        lines = [line.strip() for line in stderr_text.splitlines() if line.strip()]
        entry.status = "Error"
        entry.error = lines[-1] if lines else f"Exited with code {code}"
        entry.ready_event.set()
        self._notify()

    async def _cleanup_entry(self, entry: _TunnelEntry) -> None:
        entry.stopping = True
        if entry.process.returncode is None:
            with suppress(ProcessLookupError):
                entry.process.terminate()
            try:
                await asyncio.wait_for(entry.process.wait(), timeout=_STOP_TIMEOUT_SECONDS)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    entry.process.kill()
                with suppress(ProcessLookupError):
                    await entry.process.wait()
        for task in (entry.stdout_task, entry.wait_task):
            if task is None:
                continue
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def start(
        self,
        *,
        context: str,
        namespace: str,
        target: str,
        local_port: int,
        remote_port: int,
        address: str = "127.0.0.1",
        kubeconfig: str | None = None,
        ready_timeout: float = 5.0,
    ) -> PortForwardRow:
        """Spawn ``kubectl port-forward`` and wait up to ``ready_timeout`` for readiness."""
        command = build_port_forward_command(
            context=context,
            namespace=namespace,
            target=target,
            local_port=local_port,
            remote_port=remote_port,
            address=address,
            kubeconfig=kubeconfig,
            executable=self._executable,
        )
        tunnel_id = f"pf-{uuid.uuid4().hex[:8]}"
        while tunnel_id in self._entries:
            tunnel_id = f"pf-{uuid.uuid4().hex[:8]}"

        try:
            process = await self._spawn_fn(
                command[0],
                *command[1:],
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as error:
            raise PortForwardError(f"Failed to start port-forward: {error}") from error

        entry = _TunnelEntry(
            tunnel_id=tunnel_id,
            name=target.strip(),
            context=context.strip(),
            namespace=namespace.strip(),
            address=address,
            local_port=local_port,
            remote_port=remote_port,
            status="Starting",
            started_at=time.monotonic(),
            process=process,
            ready_event=asyncio.Event(),
        )
        self._entries[tunnel_id] = entry
        entry.stdout_task = asyncio.create_task(self._read_stdout(entry))
        entry.wait_task = asyncio.create_task(self._watch_exit(entry))
        self._notify()

        try:
            with suppress(TimeoutError):
                await asyncio.wait_for(entry.ready_event.wait(), timeout=ready_timeout)
        except asyncio.CancelledError:
            self._entries.pop(tunnel_id, None)
            await self._cleanup_entry(entry)
            raise

        if not entry.became_active and (entry.status == "Error" or process.returncode is not None):
            if entry.wait_task is not None and not entry.wait_task.done():
                with suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(entry.wait_task, timeout=0.5)
            await self._cleanup_entry(entry)
            self._entries.pop(tunnel_id, None)
            self._notify()
            raise PortForwardError(entry.error or "port-forward failed")

        return entry.to_row()

    async def stop(self, tunnel_id: str) -> bool:
        """Stop and remove the tracked tunnel matching ``tunnel_id``."""
        entry = self._entries.pop(tunnel_id, None)
        if entry is None:
            return False
        await self._cleanup_entry(entry)
        self._notify()
        return True

    async def stop_all(self) -> None:
        """Stop all tracked port-forward tunnels concurrently."""
        tunnel_ids = list(self._entries)
        if not tunnel_ids:
            return
        await asyncio.gather(*(self.stop(tid) for tid in tunnel_ids), return_exceptions=True)

    def rows(self) -> list[PortForwardRow]:
        """Return a snapshot list of :class:`PortForwardRow` for all tracked tunnels."""
        return [entry.to_row() for entry in self._entries.values()]

    def active_count(self) -> int:
        """Return the number of tunnels currently in ``Active`` or ``Starting`` status."""
        return sum(1 for entry in self._entries.values() if entry.status in {"Active", "Starting"})
