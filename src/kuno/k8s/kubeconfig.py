"""Read kubeconfigs into plain dataclasses: contexts, TLS material, auth and proxy.

Every kubeconfig on the path is merged (first file wins) and cached on the files'
``st_mtime_ns``, so refreshing the CONTEXTS view costs a few ``stat`` calls.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import os
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeAlias, cast

import orjson
import yaml

from kuno.models import ContextRow, StartupConfig

logger = logging.getLogger(__name__)

DEFAULT_NAMESPACE = "default"
IN_CLUSTER_CONTEXT = "in-cluster"
SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
EXEC_AUTH_TIMEOUT = 60.0

_CACHE_LIMIT = 8
_DEFAULT_EXEC_API_VERSION = "client.authentication.k8s.io/v1beta1"
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class UnknownContextError(ValueError):
    """The requested context (or the whole kubeconfig) is not available."""


@dataclass(frozen=True, slots=True)
class ExecAuthSpec:
    command: str
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    api_version: str | None = None


@dataclass(frozen=True, slots=True)
class TokenAuthSpec:
    token: str | None = None
    token_file: str | None = None


@dataclass(frozen=True, slots=True)
class ClientCertSpec:
    certificate_pem: str | None = None
    certificate_file: str | None = None
    key_pem: str | None = None
    key_file: str | None = None


@dataclass(frozen=True, slots=True)
class BasicAuthSpec:
    username: str
    password: str


AuthConfig: TypeAlias = ExecAuthSpec | TokenAuthSpec | ClientCertSpec | BasicAuthSpec


@dataclass(frozen=True, slots=True)
class KubeConnectionSpec:
    """Everything needed to open one HTTPS connection to a cluster."""

    context: str
    server: str
    namespace: str = DEFAULT_NAMESPACE
    certificate_authority_pem: str | None = None
    certificate_authority_file: str | None = None
    insecure_skip_tls_verify: bool = False
    proxy_url: str | None = None
    auth: AuthConfig | None = None


@dataclass(frozen=True, slots=True)
class _NamedEntry:
    """One ``clusters``/``contexts``/``users`` entry plus the file it came from."""

    data: Mapping[str, object]
    base_dir: Path


@dataclass(frozen=True, slots=True)
class KubeConfig:
    """A merged (first file wins) view of every kubeconfig on the path."""

    clusters: Mapping[str, _NamedEntry] = field(default_factory=dict)
    contexts: Mapping[str, _NamedEntry] = field(default_factory=dict)
    users: Mapping[str, _NamedEntry] = field(default_factory=dict)
    current_context: str | None = None


def _map(value: object) -> Mapping[str, object]:
    """Zero-copy view of a decoded YAML/JSON object (keys are always strings)."""
    if isinstance(value, Mapping):
        return cast("Mapping[str, object]", value)
    return {}


def _seq(value: object) -> list[object]:
    """Zero-copy view of a decoded YAML/JSON array."""
    if isinstance(value, list):
        return cast("list[object]", value)
    return []


def _str(mapping: Mapping[str, object], key: str) -> str | None:
    """A non-empty string field, or ``None``."""
    value = mapping.get(key)
    return value if isinstance(value, str) and value else None


def _decode_secret(value: object) -> str | None:
    """Decode a ``*-data`` kubeconfig field (base64, or ``!!binary`` bytes)."""
    if not isinstance(value, str | bytes) or not value:
        return None
    try:
        return (base64.b64decode(value) if isinstance(value, str) else value).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def _resolve_file(mapping: Mapping[str, object], key: str, base_dir: Path) -> str | None:
    """Resolve a kubeconfig file field relative to the kubeconfig's directory."""
    value = _str(mapping, key)
    if value is None:
        return None
    path = Path(value).expanduser()
    return str(path if path.is_absolute() else base_dir / path)


def kubeconfig_paths(config_file: str | None = None) -> list[Path]:
    """The kubeconfig paths kubectl would read, in precedence order."""
    if config_file is not None:
        return [Path(config_file).expanduser()]
    from_env = os.environ.get("KUBECONFIG", "")
    if from_env:
        return [Path(part).expanduser() for part in from_env.split(os.pathsep) if part]
    return [Path.home() / ".kube" / "config"]


def _load_document(path: Path) -> Mapping[str, object]:
    try:
        with path.open("rb") as handle:
            document: object = yaml.load(handle, Loader=_SAFE_LOADER)  # noqa: S506
    except (OSError, yaml.YAMLError) as error:
        logger.warning("Ignoring unreadable kubeconfig %s: %s", path, error)
        return {}
    return _map(document)


def _collect_entries(
    document: Mapping[str, object],
    section: str,
    body_key: str,
    base_dir: Path,
    target: dict[str, _NamedEntry],
) -> None:
    """Merge one section, keeping the first definition of each name (kubectl order)."""
    for entry in _seq(document.get(section)):
        item = _map(entry)
        name = _str(item, "name")
        if name is not None and name not in target:
            target[name] = _NamedEntry(data=_map(item.get(body_key)), base_dir=base_dir)


_KUBECONFIG_CACHE: dict[tuple[tuple[str, int], ...], KubeConfig] = {}


def load_kube_config(config_file: str | None = None) -> KubeConfig:
    """Load and merge every readable kubeconfig, cached on file mtimes."""
    paths = [path for path in kubeconfig_paths(config_file) if path.is_file()]
    key: list[tuple[str, int]] = []
    for path in paths:
        with suppress(OSError):
            key.append((str(path), path.stat().st_mtime_ns))
    cache_key = tuple(key)
    cached = _KUBECONFIG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    clusters: dict[str, _NamedEntry] = {}
    contexts: dict[str, _NamedEntry] = {}
    users: dict[str, _NamedEntry] = {}
    current_context: str | None = None
    for path in paths:
        document = _load_document(path)
        base_dir = path.parent
        _collect_entries(document, "clusters", "cluster", base_dir, clusters)
        _collect_entries(document, "contexts", "context", base_dir, contexts)
        _collect_entries(document, "users", "user", base_dir, users)
        if current_context is None:
            current_context = _str(document, "current-context")
    config = KubeConfig(clusters, contexts, users, current_context)
    if len(_KUBECONFIG_CACHE) >= _CACHE_LIMIT:
        _KUBECONFIG_CACHE.pop(next(iter(_KUBECONFIG_CACHE)))
    _KUBECONFIG_CACHE[cache_key] = config
    return config


def in_cluster_available() -> bool:
    """Whether a service-account token and API host are present."""
    token = SERVICE_ACCOUNT_DIR / "token"
    return bool(os.environ.get("KUBERNETES_SERVICE_HOST")) and token.is_file()


def in_cluster_namespace() -> str:
    """The pod's namespace, falling back to ``default``."""
    try:
        namespace = (SERVICE_ACCOUNT_DIR / "namespace").read_text(encoding="utf-8").strip()
    except OSError:
        return DEFAULT_NAMESPACE
    return namespace or DEFAULT_NAMESPACE


def _in_cluster_spec() -> KubeConnectionSpec:
    host = os.environ.get("KUBERNETES_SERVICE_HOST", "")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    token_path = SERVICE_ACCOUNT_DIR / "token"
    if not host or not token_path.is_file():
        raise UnknownContextError(f"Context {IN_CLUSTER_CONTEXT!r} is not available")
    ca_path = SERVICE_ACCOUNT_DIR / "ca.crt"
    return KubeConnectionSpec(
        context=IN_CLUSTER_CONTEXT,
        server=f"https://{host}:{port}",
        namespace=in_cluster_namespace(),
        certificate_authority_file=str(ca_path) if ca_path.is_file() else None,
        auth=TokenAuthSpec(token_file=str(token_path)),
    )


def load_context_summaries(config_file: str | None = None) -> list[ContextRow]:
    """Every selectable context, sorted by name, with the current one flagged."""
    config = load_kube_config(config_file)
    if not config.contexts:
        if in_cluster_available():
            return [
                ContextRow(
                    name=IN_CLUSTER_CONTEXT,
                    cluster=IN_CLUSTER_CONTEXT,
                    user=IN_CLUSTER_CONTEXT,
                    namespace=in_cluster_namespace(),
                    current=True,
                )
            ]
        paths = ", ".join(str(path) for path in kubeconfig_paths(config_file))
        raise UnknownContextError(f"No kubeconfig contexts found in: {paths}")
    return [
        ContextRow(
            name=name,
            cluster=_str(entry.data, "cluster") or "-",
            user=_str(entry.data, "user") or "-",
            namespace=_str(entry.data, "namespace") or DEFAULT_NAMESPACE,
            current=name == config.current_context,
        )
        for name, entry in sorted(config.contexts.items())
    ]


def load_available_context_names(config_file: str | None = None) -> list[str]:
    """The names of every selectable context, sorted."""
    return [row.name for row in load_context_summaries(config_file)]


def resolve_startup_targets(
    startup_config: StartupConfig, config_file: str | None = None
) -> StartupConfig:
    """Resolve the context/namespace to start in, honouring explicit requests."""
    config = load_kube_config(config_file)
    selected = startup_config.context
    if selected is not None:
        if selected != IN_CLUSTER_CONTEXT and selected not in config.contexts:
            raise UnknownContextError(selected)
    elif config.current_context in config.contexts:
        selected = config.current_context
    elif in_cluster_available():
        selected = IN_CLUSTER_CONTEXT
    else:
        raise UnknownContextError("No kubeconfig context is available")
    namespace = startup_config.namespace
    if namespace is None:
        entry = config.contexts.get(selected)
        namespace = None if entry is None else _str(entry.data, "namespace")
        if namespace is None and selected == IN_CLUSTER_CONTEXT:
            namespace = in_cluster_namespace()
    return StartupConfig(context=selected, namespace=namespace or DEFAULT_NAMESPACE)


def _exec_spec(config: Mapping[str, object]) -> ExecAuthSpec | None:
    command = _str(config, "command")
    if command is None:
        return None
    args = tuple(argument for argument in _seq(config.get("args")) if isinstance(argument, str))
    env: list[tuple[str, str]] = []
    for entry in _seq(config.get("env")):
        item = _map(entry)
        name, content = _str(item, "name"), _str(item, "value")
        if name is not None and content is not None:
            env.append((name, content))
    return ExecAuthSpec(command, args, tuple(env), _str(config, "apiVersion"))


def _build_auth(entry: _NamedEntry | None) -> AuthConfig | None:
    """The strongest credential the user entry offers: exec, token, cert, basic."""
    if entry is None:
        return None
    data = entry.data
    exec_spec = _exec_spec(_map(data.get("exec")))
    if exec_spec is not None:
        return exec_spec
    token = _str(data, "token")
    token_file = _resolve_file(data, "tokenFile", entry.base_dir)
    if token is not None or token_file is not None:
        return TokenAuthSpec(token, token_file)
    certificate_pem = _decode_secret(data.get("client-certificate-data"))
    certificate_file = _resolve_file(data, "client-certificate", entry.base_dir)
    if certificate_pem is not None or certificate_file is not None:
        return ClientCertSpec(
            certificate_pem,
            certificate_file,
            _decode_secret(data.get("client-key-data")),
            _resolve_file(data, "client-key", entry.base_dir),
        )
    username = _str(data, "username")
    return None if username is None else BasicAuthSpec(username, _str(data, "password") or "")


def resolve_connection_spec(context: str, config_file: str | None = None) -> KubeConnectionSpec:
    """Resolve one context into everything needed to talk to its server."""
    if context == IN_CLUSTER_CONTEXT:
        return _in_cluster_spec()
    config = load_kube_config(config_file)
    context_entry = config.contexts.get(context)
    if context_entry is None:
        raise UnknownContextError(context)
    context_data = context_entry.data
    cluster_name = _str(context_data, "cluster")
    cluster_entry = None if cluster_name is None else config.clusters.get(cluster_name)
    cluster_data = {} if cluster_entry is None else cluster_entry.data
    server = _str(cluster_data, "server")
    if server is None:
        raise UnknownContextError(f"Context {context!r} does not define a cluster server")
    base_dir = Path.cwd() if cluster_entry is None else cluster_entry.base_dir
    user_name = _str(context_data, "user")
    return KubeConnectionSpec(
        context=context,
        server=server,
        namespace=_str(context_data, "namespace") or DEFAULT_NAMESPACE,
        certificate_authority_pem=_decode_secret(cluster_data.get("certificate-authority-data")),
        certificate_authority_file=_resolve_file(cluster_data, "certificate-authority", base_dir),
        insecure_skip_tls_verify=cluster_data.get("insecure-skip-tls-verify") is True,
        proxy_url=_str(cluster_data, "proxy-url"),
        auth=_build_auth(None if user_name is None else config.users.get(user_name)),
    )


async def run_exec_auth(
    spec: ExecAuthSpec,
) -> tuple[str | None, datetime | None, str | None, str | None]:
    """Run a kubeconfig exec plugin: ``(token, expiration, certificate_pem, key_pem)``."""
    api_version = _DEFAULT_EXEC_API_VERSION if spec.api_version is None else spec.api_version
    environment = dict(os.environ)
    environment.update(dict(spec.env))
    environment["KUBERNETES_EXEC_INFO"] = orjson.dumps(
        {"apiVersion": api_version, "kind": "ExecCredential", "spec": {"interactive": False}}
    ).decode("utf-8")
    try:
        process = await asyncio.create_subprocess_exec(
            spec.command,
            *spec.args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
        )
    except OSError as error:
        raise RuntimeError(f"exec auth plugin {spec.command!r} failed to start: {error}") from error
    try:
        async with asyncio.timeout(EXEC_AUTH_TIMEOUT):
            stdout, stderr = await process.communicate()
    except TimeoutError as error:
        process.kill()
        with suppress(ProcessLookupError):
            await process.wait()
        raise RuntimeError(f"exec auth plugin {spec.command!r} timed out") from error
    if process.returncode != 0:
        tail = stderr.decode("utf-8", errors="replace").strip()[-400:] or "no stderr output"
        raise RuntimeError(f"exec auth plugin {spec.command!r} failed: {tail}")
    try:
        payload: object = orjson.loads(stdout)
    except orjson.JSONDecodeError as error:
        raise RuntimeError(f"exec auth plugin {spec.command!r} returned invalid JSON") from error
    status = _map(_map(payload).get("status"))
    expiration = status.get("expirationTimestamp")
    moment: datetime | None = None
    if isinstance(expiration, str) and expiration:
        try:
            parsed = datetime.fromisoformat(expiration)
        except ValueError:
            parsed = None
        moment = None if parsed is None else parsed.replace(tzinfo=parsed.tzinfo or UTC)
    return (
        _str(status, "token"),
        moment,
        _str(status, "clientCertificateData"),
        _str(status, "clientKeyData"),
    )
