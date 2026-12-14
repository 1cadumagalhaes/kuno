"""Tests for kubeconfig loading, merging, context resolution and exec plugins."""

from __future__ import annotations

import asyncio
import base64
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import orjson
import pytest
from tests.fakes import SAMPLE_KUBECONFIG_YAML

from kuno.k8s import kubeconfig
from kuno.k8s.kubeconfig import (
    IN_CLUSTER_CONTEXT,
    BasicAuthSpec,
    ClientCertSpec,
    ExecAuthSpec,
    KubeConnectionSpec,
    TokenAuthSpec,
    UnknownContextError,
    kubeconfig_paths,
    load_available_context_names,
    load_context_summaries,
    load_kube_config,
    resolve_connection_spec,
    resolve_startup_targets,
    run_exec_auth,
)
from kuno.models import ContextRow, StartupConfig

_SAMPLE_BEARER = "tok-prod"
_SAMPLE_CRED = "pw-here"
_CERT_PEM = "-----BEGIN CERTIFICATE-----\nCERT\n-----END CERTIFICATE-----\n"
_KEY_PEM = "-----BEGIN PRIVATE KEY-----\nKEY\n-----END PRIVATE KEY-----\n"
_CA_PEM = "-----BEGIN CERTIFICATE-----\nCA\n-----END CERTIFICATE-----\n"

_EMPTY_CONFIG = """apiVersion: v1
kind: Config
"""

_BARE_CONTEXT_CONFIG = """apiVersion: v1
kind: Config
clusters:
  - name: bare-cluster
    cluster:
      server: https://bare.example:6443
contexts:
  - name: bare
    context:
      cluster: bare-cluster
      user: bare-user
users:
  - name: bare-user
    user:
      username: admin
"""

_NO_SERVER_CONFIG = """apiVersion: v1
kind: Config
contexts:
  - name: broken
    context:
      cluster: missing-cluster
      user: nobody
"""

_OVERLAY_CONFIG = """apiVersion: v1
kind: Config
current-context: dev
clusters:
  - name: dev-cluster
    cluster:
      server: https://dev.example:6443
contexts:
  - name: prod
    context:
      cluster: dev-cluster
      user: dev-user
      namespace: shadow
  - name: dev
    context:
      cluster: dev-cluster
      user: dev-user
      namespace: dev
users:
  - name: dev-user
    user:
      token: dev-token
"""


def _exec_config(api_version: str | None = "client.authentication.k8s.io/v1") -> str:
    version_line = "" if api_version is None else f"        apiVersion: {api_version}\n"
    return f"""apiVersion: v1
kind: Config
current-context: eks
clusters:
  - name: eks-cluster
    cluster:
      server: https://eks.example:443
contexts:
  - name: eks
    context:
      cluster: eks-cluster
      user: eks-user
      namespace: ops
users:
  - name: eks-user
    user:
      exec:
{version_line}        command: aws
        args: ["eks", "get-token"]
        env:
          - name: AWS_PROFILE
            value: prod
"""


def _cert_data_config() -> str:
    cert = base64.b64encode(_CERT_PEM.encode("utf-8")).decode("ascii")
    key = base64.b64encode(_KEY_PEM.encode("utf-8")).decode("ascii")
    return f"""apiVersion: v1
kind: Config
clusters:
  - name: cert-cluster
    cluster:
      server: https://cert.example:6443
contexts:
  - name: cert
    context:
      cluster: cert-cluster
      user: cert-user
users:
  - name: cert-user
    user:
      client-certificate-data: {cert}
      client-key-data: !!binary {key}
"""


_CERT_FILE_CONFIG = """apiVersion: v1
kind: Config
clusters:
  - name: file-cluster
    cluster:
      server: https://file.example:6443
contexts:
  - name: file
    context:
      cluster: file-cluster
      user: file-user
users:
  - name: file-user
    user:
      client-certificate: certs/client.crt
      client-key: certs/client.key
"""


def _tls_config() -> str:
    ca = base64.b64encode(_CA_PEM.encode("utf-8")).decode("ascii")
    return f"""apiVersion: v1
kind: Config
clusters:
  - name: tls-cluster
    cluster:
      server: https://tls.example:6443
      certificate-authority-data: {ca}
      certificate-authority: certs/ca.crt
      insecure-skip-tls-verify: true
      proxy-url: http://proxy.example:3128
contexts:
  - name: tls
    context:
      cluster: tls-cluster
      user: tls-user
users:
  - name: tls-user
    user:
      username: admin
      password: {_SAMPLE_CRED}
"""


@dataclass(frozen=True, slots=True)
class _Spawn:
    argv: tuple[str, ...]
    env: dict[str, str]


class _FakeProcess:
    def __init__(
        self,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        *,
        hangs: bool = False,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.hangs = hangs
        self.killed = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self.hangs:
            raise TimeoutError
        return self.stdout, self.stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return self.returncode


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _use_config(monkeypatch: pytest.MonkeyPatch, *paths: Path) -> None:
    monkeypatch.setenv("KUBECONFIG", os.pathsep.join(str(path) for path in paths))


def _install_process(monkeypatch: pytest.MonkeyPatch, process: _FakeProcess) -> list[_Spawn]:
    spawns: list[_Spawn] = []

    async def _fake(*argv: str, env: dict[str, str] | None = None, **_: object) -> _FakeProcess:
        spawns.append(_Spawn(argv=argv, env=dict(env or {})))
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake)
    return spawns


def _service_account_dir(root: Path) -> Path:
    directory = root / "serviceaccount"
    directory.mkdir()
    (directory / "token").write_text("sa-token\n", encoding="utf-8")
    (directory / "namespace").write_text("kube-system\n", encoding="utf-8")
    (directory / "ca.crt").write_text(_CA_PEM, encoding="utf-8")
    return directory


# --- paths and loading ------------------------------------------------------------


def test_kubeconfig_paths_prefers_the_explicit_file(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit.yaml"
    assert kubeconfig_paths(str(explicit)) == [explicit]


def test_kubeconfig_paths_reads_the_environment_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "a.yaml", tmp_path / "b.yaml"
    _use_config(monkeypatch, first, second)
    assert kubeconfig_paths() == [first, second]


def test_kubeconfig_paths_defaults_to_the_home_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KUBECONFIG", raising=False)
    assert kubeconfig_paths() == [Path.home() / ".kube" / "config"]


def test_load_kube_config_reads_every_section(isolated_env: Path) -> None:
    config = load_kube_config()
    assert sorted(config.clusters) == ["prod-cluster", "staging-cluster"]
    assert sorted(config.contexts) == ["prod", "staging"]
    assert sorted(config.users) == ["prod-user", "staging-user"]
    assert config.current_context == "prod"
    prod = config.contexts["prod"]
    assert prod.base_dir == isolated_env.parent


def test_load_kube_config_merges_first_file_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _write(tmp_path / "first.yaml", SAMPLE_KUBECONFIG_YAML)
    second = _write(tmp_path / "second.yaml", _OVERLAY_CONFIG)
    _use_config(monkeypatch, first, second)
    config = load_kube_config()
    assert sorted(config.contexts) == ["dev", "prod", "staging"]
    assert config.current_context == "prod"
    assert config.contexts["prod"].data["namespace"] == "payments"
    assert config.contexts["dev"].data["namespace"] == "dev"


def test_load_kube_config_caches_until_the_mtime_changes(isolated_env: Path) -> None:
    first = load_kube_config()
    assert load_kube_config() is first
    stamp = isolated_env.stat().st_mtime_ns
    isolated_env.write_text(
        SAMPLE_KUBECONFIG_YAML.replace("current-context: prod", "current-context: staging"),
        encoding="utf-8",
    )
    os.utime(isolated_env, ns=(stamp + 1_000_000, stamp + 1_000_000))
    refreshed = load_kube_config()
    assert refreshed is not first
    assert refreshed.current_context == "staging"
    assert len(kubeconfig._KUBECONFIG_CACHE) == 2


def test_load_kube_config_evicts_oldest_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for index in range(kubeconfig._CACHE_LIMIT + 1):
        path = _write(tmp_path / f"config-{index}.yaml", SAMPLE_KUBECONFIG_YAML)
        _use_config(monkeypatch, path)
        load_kube_config()
    assert len(kubeconfig._KUBECONFIG_CACHE) == kubeconfig._CACHE_LIMIT


def test_load_kube_config_ignores_unreadable_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    broken = _write(tmp_path / "broken.yaml", "clusters: [unclosed\n  - :\n")
    _use_config(monkeypatch, broken, tmp_path / "absent.yaml")
    with caplog.at_level(logging.WARNING):
        config = load_kube_config()
    assert config.clusters == {}
    assert config.current_context is None
    assert "Ignoring unreadable kubeconfig" in caplog.text


# --- contexts ----------------------------------------------------------------------


def test_load_context_summaries_flags_the_current_context(isolated_env: Path) -> None:
    rows = load_context_summaries()
    assert [row.name for row in rows] == ["prod", "staging"]
    assert rows[0].current is True
    assert rows[1].current is False
    assert rows[0].cluster == "prod-cluster"
    assert rows[0].user == "prod-user"
    assert rows[0].namespace == "payments"


def test_load_context_summaries_prefers_in_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config(monkeypatch, _write(tmp_path / "empty.yaml", _EMPTY_CONFIG))
    monkeypatch.setattr(kubeconfig, "in_cluster_available", lambda: True)
    monkeypatch.setattr(kubeconfig, "in_cluster_namespace", lambda: "kube-system")
    assert load_context_summaries() == [
        ContextRow(
            name=IN_CLUSTER_CONTEXT,
            cluster=IN_CLUSTER_CONTEXT,
            user=IN_CLUSTER_CONTEXT,
            namespace="kube-system",
            current=True,
        )
    ]


def test_load_context_summaries_raises_without_any_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = _write(tmp_path / "empty.yaml", _EMPTY_CONFIG)
    _use_config(monkeypatch, empty)
    monkeypatch.setattr(kubeconfig, "in_cluster_available", lambda: False)
    with pytest.raises(UnknownContextError, match="No kubeconfig contexts found in"):
        load_context_summaries()


def test_load_available_context_names(isolated_env: Path) -> None:
    assert load_available_context_names() == ["prod", "staging"]


def test_resolve_startup_targets_uses_the_current_context(isolated_env: Path) -> None:
    assert resolve_startup_targets(StartupConfig()) == StartupConfig(
        context="prod", namespace="payments"
    )


def test_resolve_startup_targets_honours_explicit_requests(isolated_env: Path) -> None:
    targets = resolve_startup_targets(StartupConfig(context="staging", namespace="custom"))
    assert targets == StartupConfig(context="staging", namespace="custom")


def test_resolve_startup_targets_defaults_the_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config(monkeypatch, _write(tmp_path / "bare.yaml", _BARE_CONTEXT_CONFIG))
    assert resolve_startup_targets(StartupConfig(context="bare")) == StartupConfig(
        context="bare", namespace="default"
    )


def test_resolve_startup_targets_rejects_an_unknown_context(isolated_env: Path) -> None:
    with pytest.raises(UnknownContextError, match="nope"):
        resolve_startup_targets(StartupConfig(context="nope"))


def test_resolve_startup_targets_requires_a_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config(monkeypatch, _write(tmp_path / "empty.yaml", _EMPTY_CONFIG))
    monkeypatch.setattr(kubeconfig, "in_cluster_available", lambda: False)
    with pytest.raises(UnknownContextError, match="No kubeconfig context is available"):
        resolve_startup_targets(StartupConfig())


def test_resolve_startup_targets_reads_the_in_cluster_namespace(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kubeconfig, "SERVICE_ACCOUNT_DIR", _service_account_dir(tmp_path))
    targets = resolve_startup_targets(StartupConfig(context=IN_CLUSTER_CONTEXT))
    assert targets == StartupConfig(context=IN_CLUSTER_CONTEXT, namespace="kube-system")


# --- connection specs --------------------------------------------------------------


def test_resolve_connection_spec_reads_a_token_context(isolated_env: Path) -> None:
    spec = resolve_connection_spec("prod")
    assert spec == KubeConnectionSpec(
        context="prod",
        server="https://prod.example:6443",
        namespace="payments",
        auth=TokenAuthSpec(token=_SAMPLE_BEARER),
    )


def test_resolve_connection_spec_reads_exec_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config(monkeypatch, _write(tmp_path / "exec.yaml", _exec_config()))
    spec = resolve_connection_spec("eks")
    assert spec.server == "https://eks.example:443"
    assert spec.namespace == "ops"
    assert spec.auth == ExecAuthSpec(
        command="aws",
        args=("eks", "get-token"),
        env=(("AWS_PROFILE", "prod"),),
        api_version="client.authentication.k8s.io/v1",
    )


def test_resolve_connection_spec_defaults_the_exec_api_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config(monkeypatch, _write(tmp_path / "exec.yaml", _exec_config(api_version=None)))
    spec = resolve_connection_spec("eks")
    assert isinstance(spec.auth, ExecAuthSpec)
    assert spec.auth.api_version is None


def test_resolve_connection_spec_decodes_inline_client_certificates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config(monkeypatch, _write(tmp_path / "cert.yaml", _cert_data_config()))
    assert resolve_connection_spec("cert").auth == ClientCertSpec(
        certificate_pem=_CERT_PEM,
        key_pem=_KEY_PEM,
    )


def test_resolve_connection_spec_resolves_relative_certificate_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write(tmp_path / "files.yaml", _CERT_FILE_CONFIG)
    _use_config(monkeypatch, config_path)
    assert resolve_connection_spec("file").auth == ClientCertSpec(
        certificate_file=str(tmp_path / "certs" / "client.crt"),
        key_file=str(tmp_path / "certs" / "client.key"),
    )


def test_resolve_connection_spec_reads_tls_flags_and_basic_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config(monkeypatch, _write(tmp_path / "tls.yaml", _tls_config()))
    assert resolve_connection_spec("tls") == KubeConnectionSpec(
        context="tls",
        server="https://tls.example:6443",
        certificate_authority_pem=_CA_PEM,
        certificate_authority_file=str(tmp_path / "certs" / "ca.crt"),
        insecure_skip_tls_verify=True,
        proxy_url="http://proxy.example:3128",
        auth=BasicAuthSpec(username="admin", password=_SAMPLE_CRED),
    )


def test_resolve_connection_spec_rejects_an_unknown_context(isolated_env: Path) -> None:
    with pytest.raises(UnknownContextError, match="ghost"):
        resolve_connection_spec("ghost")


def test_resolve_connection_spec_requires_a_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config(monkeypatch, _write(tmp_path / "broken.yaml", _NO_SERVER_CONFIG))
    with pytest.raises(UnknownContextError, match="does not define a cluster server"):
        resolve_connection_spec("broken")


def test_resolve_connection_spec_reads_the_in_cluster_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _service_account_dir(tmp_path)
    monkeypatch.setattr(kubeconfig, "SERVICE_ACCOUNT_DIR", directory)
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "6443")
    assert resolve_connection_spec(IN_CLUSTER_CONTEXT) == KubeConnectionSpec(
        context=IN_CLUSTER_CONTEXT,
        server="https://10.0.0.1:6443",
        namespace="kube-system",
        certificate_authority_file=str(directory / "ca.crt"),
        auth=TokenAuthSpec(token_file=str(directory / "token")),
    )


def test_resolve_connection_spec_rejects_an_unavailable_in_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kubeconfig, "SERVICE_ACCOUNT_DIR", tmp_path / "missing")
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    with pytest.raises(UnknownContextError, match="not available"):
        resolve_connection_spec(IN_CLUSTER_CONTEXT)


# --- exec plugins ------------------------------------------------------------------


def _exec_payload(status: dict[str, object]) -> bytes:
    body: dict[str, object] = {
        "apiVersion": "client.authentication.k8s.io/v1",
        "kind": "ExecCredential",
        "status": status,
    }
    return orjson.dumps(body)


async def test_run_exec_auth_returns_the_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    process = _FakeProcess(
        _exec_payload(
            {
                "token": "exec-token",
                "expirationTimestamp": "2030-01-01T00:00:00Z",
                "clientCertificateData": "CERT-PEM",
                "clientKeyData": "KEY-PEM",
            }
        )
    )
    spawns = _install_process(monkeypatch, process)
    spec = ExecAuthSpec(
        command="aws",
        args=("eks", "get-token"),
        env=(("AWS_PROFILE", "prod"),),
        api_version="client.authentication.k8s.io/v1",
    )
    credentials = await run_exec_auth(spec)
    assert credentials == (
        "exec-token",
        datetime(2030, 1, 1, tzinfo=UTC),
        "CERT-PEM",
        "KEY-PEM",
    )
    assert spawns[0].argv == ("aws", "eks", "get-token")
    assert spawns[0].env["AWS_PROFILE"] == "prod"
    info = spawns[0].env["KUBERNETES_EXEC_INFO"]
    assert '"apiVersion":"client.authentication.k8s.io/v1"' in info
    assert '"kind":"ExecCredential"' in info
    assert '"interactive":false' in info


async def test_run_exec_auth_defaults_the_api_version(monkeypatch: pytest.MonkeyPatch) -> None:
    spawns = _install_process(monkeypatch, _FakeProcess(_exec_payload({"token": "t"})))
    credentials = await run_exec_auth(ExecAuthSpec(command="gke"))
    assert credentials == ("t", None, None, None)
    info = spawns[0].env["KUBERNETES_EXEC_INFO"]
    assert '"apiVersion":"client.authentication.k8s.io/v1beta1"' in info


async def test_run_exec_auth_ignores_an_invalid_expiration(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = _exec_payload({"token": "t", "expirationTimestamp": "whenever"})
    _install_process(monkeypatch, _FakeProcess(payload))
    assert await run_exec_auth(ExecAuthSpec(command="oidc")) == ("t", None, None, None)


async def test_run_exec_auth_reports_plugin_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_process(monkeypatch, _FakeProcess(b"", b"boom\n", returncode=1))
    with pytest.raises(RuntimeError, match="failed: boom"):
        await run_exec_auth(ExecAuthSpec(command="aws"))


async def test_run_exec_auth_reports_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_process(monkeypatch, _FakeProcess(b"not json"))
    with pytest.raises(RuntimeError, match="returned invalid JSON"):
        await run_exec_auth(ExecAuthSpec(command="aws"))


async def test_run_exec_auth_kills_a_timed_out_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    process = _FakeProcess(hangs=True)
    _install_process(monkeypatch, process)
    with pytest.raises(RuntimeError, match="timed out"):
        await run_exec_auth(ExecAuthSpec(command="aws"))
    assert process.killed is True


async def test_run_exec_auth_reports_spawn_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _missing(*_: object, **__: object) -> _FakeProcess:
        raise FileNotFoundError("aws")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _missing)
    with pytest.raises(RuntimeError, match="failed to start"):
        await run_exec_auth(ExecAuthSpec(command="aws"))
