"""Tests for the asyncio Kubernetes API client: requests, auth, streaming, TLS files."""

from __future__ import annotations

import asyncio
import ssl
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import aiohttp
import orjson
import pytest

from kuno.k8s import client as client_module
from kuno.k8s.client import (
    CONNECT_LIMIT,
    JSON_CONTENT_TYPE,
    PATCH_CONTENT_TYPE,
    KubeApiError,
    KubeClient,
    WatchEvent,
)
from kuno.k8s.kubeconfig import (
    AuthConfig,
    BasicAuthSpec,
    ClientCertSpec,
    ExecAuthSpec,
    KubeConnectionSpec,
    TokenAuthSpec,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence
    from datetime import datetime

_BEARER = "tok-here"
_CRED = "pw-here"
_UNAUTHORIZED = orjson.dumps({"message": "Unauthorized", "reason": "Unauthorized"})


class _Content:
    def __init__(self, chunks: Sequence[bytes], error: Exception | None = None) -> None:
        self._chunks = list(chunks)
        self._error = error

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk
        if self._error is not None:
            raise self._error


class _Response:
    def __init__(
        self,
        status: int = 200,
        body: bytes = b"",
        *,
        reason: str | None = "OK",
        chunks: Sequence[bytes] = (),
        stream_error: Exception | None = None,
    ) -> None:
        self.status = status
        self.reason = reason
        self.body = body
        self.content = _Content(chunks, error=stream_error)
        self.released = False

    async def read(self) -> bytes:
        return self.body

    def release(self) -> None:
        self.released = True


@dataclass(frozen=True, slots=True)
class _Request:
    method: str
    url: str
    kwargs: dict[str, object]


class _Session:
    def __init__(self, *responses: _Response) -> None:
        self.responses = list(responses)
        self.requests: list[_Request] = []
        self.error: Exception | None = None
        self.closed = False

    async def request(self, method: str, url: str, **kwargs: object) -> _Response:
        self.requests.append(_Request(method, url, kwargs))
        if self.error is not None:
            raise self.error
        return self.responses[min(len(self.requests), len(self.responses)) - 1]

    async def close(self) -> None:
        self.closed = True


def _exists(path: str) -> bool:
    return Path(path).exists()


def _spec(
    *,
    auth: AuthConfig | None = None,
    proxy_url: str | None = None,
    insecure: bool = False,
    server: str = "https://prod.example:6443",
) -> KubeConnectionSpec:
    return KubeConnectionSpec(
        context="prod",
        server=server,
        proxy_url=proxy_url,
        insecure_skip_tls_verify=insecure,
        auth=auth,
    )


def _client(
    monkeypatch: pytest.MonkeyPatch,
    spec: KubeConnectionSpec,
    session: _Session,
    *,
    reusable: bool = False,
) -> KubeClient:
    client = KubeClient(spec.context, reusable=reusable)
    monkeypatch.setattr(client, "_spec", spec)
    monkeypatch.setattr(client, "_session", session)
    return client


# --- requests ----------------------------------------------------------------------


async def test_get_json_sends_proxy_url_and_bearer_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _Session(_Response(body=orjson.dumps({"items": []})))
    spec = _spec(auth=TokenAuthSpec(token=_BEARER), proxy_url="http://proxy.example:3128")
    client = _client(monkeypatch, spec, session)

    payload = await client.get_json("/api/v1/pods", params={"labelSelector": "app=api"})

    assert payload == {"items": []}
    request = session.requests[0]
    assert request.method == "GET"
    assert request.url == "https://prod.example:6443/api/v1/pods"
    assert request.kwargs["proxy"] == "http://proxy.example:3128"
    assert request.kwargs["params"] == {"labelSelector": "app=api"}
    assert request.kwargs["headers"] == {"Authorization": f"Bearer {_BEARER}"}
    assert "auth" not in request.kwargs
    assert request.kwargs["data"] is None


async def test_url_drops_a_trailing_server_slash(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response(body=b"{}"))
    client = _client(monkeypatch, _spec(server="https://prod.example:6443/"), session)
    await client.get_json("/api/v1/pods")
    assert session.requests[0].url == "https://prod.example:6443/api/v1/pods"


@pytest.mark.parametrize(
    ("body", "match"),
    [(b"not json", "invalid JSON"), (b'["a"]', "unexpected payload")],
)
async def test_get_json_rejects_bad_payloads(
    monkeypatch: pytest.MonkeyPatch, body: bytes, match: str
) -> None:
    client = _client(monkeypatch, _spec(), _Session(_Response(body=body)))
    with pytest.raises(KubeApiError, match=match) as caught:
        await client.get_json("/api/v1/pods")
    assert caught.value.status == 0


async def test_get_text_decodes_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response(body="hello ✓".encode()))
    client = _client(monkeypatch, _spec(), session)
    assert await client.get_text("/api/v1/pods/api-0/log") == "hello ✓"
    assert session.requests[0].method == "GET"


async def test_delete_sends_a_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response(body=b""))
    client = _client(monkeypatch, _spec(), session)
    assert await client.delete("/api/v1/namespaces/payments/pods/api-0") is None
    assert session.requests[0].method == "DELETE"
    assert session.requests[0].url.endswith("/api/v1/namespaces/payments/pods/api-0")


async def test_patch_json_encodes_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response(body=orjson.dumps({"kind": "Deployment"})))
    client = _client(monkeypatch, _spec(), session)
    body: dict[str, object] = {"spec": {"replicas": 3}}

    payload = await client.patch_json("/apis/apps/v1/namespaces/payments/deployments/api", body)

    assert payload == {"kind": "Deployment"}
    request = session.requests[0]
    assert request.method == "PATCH"
    assert request.kwargs["data"] == orjson.dumps(body)
    assert request.kwargs["headers"] == {"Content-Type": PATCH_CONTENT_TYPE}


async def test_patch_json_accepts_a_custom_content_type(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response(body=b"{}"))
    client = _client(monkeypatch, _spec(), session)
    content_type = "application/strategic-merge-patch+json"
    await client.patch_json("/api/v1/pods/api-0", {"a": 1}, content_type=content_type)
    assert session.requests[0].kwargs["headers"] == {"Content-Type": content_type}


async def test_post_json_encodes_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response(body=orjson.dumps({"kind": "Job"})))
    client = _client(monkeypatch, _spec(), session)
    body: dict[str, object] = {"metadata": {"generateName": "job-"}}

    payload = await client.post_json("/apis/batch/v1/namespaces/payments/jobs", body)

    assert payload == {"kind": "Job"}
    request = session.requests[0]
    assert request.method == "POST"
    assert request.url == "https://prod.example:6443/apis/batch/v1/namespaces/payments/jobs"
    assert request.kwargs["data"] == orjson.dumps(body)
    assert request.kwargs["headers"] == {"Content-Type": JSON_CONTENT_TYPE}


async def test_post_json_accepts_a_custom_content_type(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response(body=b"{}"))
    client = _client(monkeypatch, _spec(), session)
    content_type = "application/vnd.kubernetes.protobuf"
    await client.post_json("/api/v1/namespaces/payments/pods", {"a": 1}, content_type=content_type)
    assert session.requests[0].kwargs["headers"] == {"Content-Type": content_type}


async def test_post_json_propagates_http_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    body = orjson.dumps({"message": "jobs is forbidden", "reason": "Forbidden"})
    session = _Session(_Response(status=403, body=body))
    client = _client(monkeypatch, _spec(), session)

    with pytest.raises(KubeApiError, match="jobs is forbidden") as caught:
        await client.post_json("/apis/batch/v1/jobs", {"a": 1})

    assert caught.value.status == 403
    assert caught.value.reason == "Forbidden"


async def test_transport_errors_become_status_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response())
    session.error = aiohttp.ClientError("boom")
    client = _client(monkeypatch, _spec(), session)
    with pytest.raises(KubeApiError, match="request failed: boom") as caught:
        await client.get_json("/api/v1/pods")
    assert caught.value.status == 0


async def test_calls_reject_an_unconnected_client(monkeypatch: pytest.MonkeyPatch) -> None:
    client = KubeClient("prod")

    async def _noop() -> None:
        return None

    monkeypatch.setattr(client, "connect", _noop)
    with pytest.raises(KubeApiError, match="not connected") as caught:
        await client.get_json("/api/v1/pods")
    assert caught.value.status == 0


# --- credentials ------------------------------------------------------------------


async def test_token_file_credentials_are_read_on_refresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("file-token\n", encoding="utf-8")
    session = _Session(_Response(body=b"{}"))
    client = _client(monkeypatch, _spec(auth=TokenAuthSpec(token_file=str(token_file))), session)

    await client.get_json("/api/v1/pods")
    token_file.write_text("rotated\n", encoding="utf-8")
    await client.invalidate()
    assert client._session is None
    assert client._token is None


async def test_missing_token_file_sends_no_authorization(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _Session(_Response(body=b"{}"))
    spec = _spec(auth=TokenAuthSpec(token_file=str(tmp_path / "absent")))
    client = _client(monkeypatch, spec, session)
    await client.get_json("/api/v1/pods")
    assert session.requests[0].kwargs["headers"] == {}


async def test_401_refreshes_a_token_and_retries_once(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_Response(status=401, body=_UNAUTHORIZED), _Response(body=b"{}"))
    client = _client(monkeypatch, _spec(auth=TokenAuthSpec(token=_BEARER)), session)

    assert await client.get_json("/api/v1/pods") == {}

    assert len(session.requests) == 2
    assert session.responses[0].released is True
    assert session.requests[1].kwargs["headers"] == {"Authorization": f"Bearer {_BEARER}"}


async def test_401_reruns_the_exec_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[ExecAuthSpec] = []

    async def _fake_exec(
        spec: ExecAuthSpec,
    ) -> tuple[str | None, datetime | None, str | None, str | None]:
        calls.append(spec)
        return f"exec-{len(calls)}", None, None, None

    monkeypatch.setattr(client_module, "run_exec_auth", _fake_exec)
    session = _Session(_Response(status=401, body=_UNAUTHORIZED), _Response(body=b"{}"))
    spec = _spec(auth=ExecAuthSpec(command="aws", args=("eks", "get-token")))
    client = _client(monkeypatch, spec, session)

    assert await client.get_json("/api/v1/pods") == {}

    assert len(calls) == 2
    assert session.requests[1].kwargs["headers"] == {"Authorization": "Bearer exec-2"}


_NO_REFRESH_SPECS = (
    pytest.param(_spec(), id="anonymous"),
    pytest.param(_spec(auth=BasicAuthSpec(username="admin", password=_CRED)), id="basic"),
    pytest.param(_spec(auth=ClientCertSpec()), id="client-cert"),
)


@pytest.mark.parametrize("spec", _NO_REFRESH_SPECS)
async def test_401_is_not_retried_without_a_refreshable_credential(
    monkeypatch: pytest.MonkeyPatch, spec: KubeConnectionSpec
) -> None:
    session = _Session(_Response(status=401, body=_UNAUTHORIZED))
    client = _client(monkeypatch, spec, session)

    with pytest.raises(KubeApiError, match="Unauthorized") as caught:
        await client.get_json("/api/v1/pods")

    assert caught.value.status == 401
    assert caught.value.reason == "Unauthorized"
    assert len(session.requests) == 1
    assert session.responses[0].released is True


async def test_401_twice_surfaces_the_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(
        _Response(status=401, body=_UNAUTHORIZED),
        _Response(status=401, body=_UNAUTHORIZED),
    )
    client = _client(monkeypatch, _spec(auth=TokenAuthSpec(token=_BEARER)), session)

    with pytest.raises(KubeApiError, match="Unauthorized") as caught:
        await client.get_json("/api/v1/pods")

    assert caught.value.status == 401
    assert caught.value.reason == "Unauthorized"
    assert len(session.requests) == 2


_ERROR_CASES: tuple[tuple[bytes, str | None, int, str, str], ...] = (
    (
        orjson.dumps({"message": "pods is forbidden", "reason": "Forbidden"}),
        "Forbidden",
        403,
        "pods is forbidden",
        "Forbidden",
    ),
    (b"plain failure", "Forbidden", 403, "plain failure", "Forbidden"),
    (b"", "Internal Server Error", 500, "Internal Server Error", "Internal Server Error"),
    (b"", None, 500, "HTTP 500", "HTTP 500"),
)


@pytest.mark.parametrize(("body", "reason", "status", "message", "api_reason"), _ERROR_CASES)
async def test_status_errors_expose_message_and_reason(
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
    reason: str | None,
    status: int,
    message: str,
    api_reason: str,
) -> None:
    response = _Response(status=status, body=body, reason=reason)
    client = _client(monkeypatch, _spec(), _Session(response))

    with pytest.raises(KubeApiError) as caught:
        await client.get_json("/api/v1/pods")

    assert caught.value.message == message
    assert caught.value.reason == api_reason
    assert caught.value.status == status
    assert response.released is True


async def test_status_error_bodies_are_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, _spec(), _Session(_Response(status=500, body=b"x" * 400)))
    with pytest.raises(KubeApiError) as caught:
        await client.get_json("/api/v1/pods")
    assert len(caught.value.message) == 300


# --- streaming --------------------------------------------------------------------


async def test_stream_lines_strips_line_endings_and_releases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = [b"first\r\n", b"second\n", b"\r\n", b"last"]
    session = _Session(_Response(chunks=chunks))
    client = _client(monkeypatch, _spec(), session)

    lines = [line async for line in client.stream_lines("/api/v1/pods/api-0/log")]

    assert lines == ["first", "second", "", "last"]
    assert session.responses[0].released is True
    assert session.requests[0].kwargs["params"] is None
    assert isinstance(session.requests[0].kwargs["timeout"], aiohttp.ClientTimeout)


async def test_stream_lines_rejects_an_error_status(monkeypatch: pytest.MonkeyPatch) -> None:
    body = orjson.dumps({"message": "pod not found", "reason": "NotFound"})
    session = _Session(_Response(status=404, body=body))
    client = _client(monkeypatch, _spec(), session)
    stream = client.stream_lines("/api/v1/pods/api-0/log")

    with pytest.raises(KubeApiError, match="pod not found") as caught:
        await anext(stream)

    assert caught.value.status == 404
    assert session.responses[0].released is True


async def test_watch_parses_events_and_merges_params(monkeypatch: pytest.MonkeyPatch) -> None:
    payloads = [
        orjson.dumps({"type": "ADDED", "object": {"kind": "Pod", "metadata": {"name": "api-0"}}}),
        b"not json",
        orjson.dumps({"type": "GARBAGE", "object": {}}),
        orjson.dumps({"type": "MODIFIED", "object": "nope"}),
        b"",
        orjson.dumps({"type": "DELETED", "object": {"kind": "Pod", "metadata": {"name": "api-1"}}}),
    ]
    session = _Session(_Response(chunks=[payload + b"\n" for payload in payloads]))
    client = _client(monkeypatch, _spec(), session)

    events = [
        event
        async for event in client.watch(
            "/api/v1/namespaces/payments/pods",
            resource_version="42",
            params={"fieldSelector": "metadata.name=api-0"},
        )
    ]

    assert isinstance(events[0], WatchEvent)
    assert [event.event_type for event in events] == ["ADDED", "DELETED"]
    assert events[0].obj == {"kind": "Pod", "metadata": {"name": "api-0"}}
    assert session.requests[0].kwargs["params"] == {
        "watch": "true",
        "allowWatchBookmarks": "true",
        "resourceVersion": "42",
        "fieldSelector": "metadata.name=api-0",
    }


async def test_watch_sends_only_the_default_params(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = orjson.dumps({"type": "BOOKMARK", "object": {"kind": "Pod"}})
    session = _Session(_Response(chunks=[payload + b"\n"]))
    client = _client(monkeypatch, _spec(), session)

    events = [event async for event in client.watch("/api/v1/pods", resource_version="9")]

    assert [event.event_type for event in events] == ["BOOKMARK"]
    assert session.requests[0].kwargs["params"] == {
        "watch": "true",
        "allowWatchBookmarks": "true",
        "resourceVersion": "9",
    }


# --- sessions and TLS material ----------------------------------------------------


async def test_connect_opens_one_session_and_applies_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = _spec(auth=TokenAuthSpec(token=_BEARER))
    session = _Session(_Response(body=b"{}"))
    connectors: list[dict[str, object]] = []

    def _connector(**kwargs: object) -> object:
        connectors.append(kwargs)
        return object()

    monkeypatch.setattr(client_module, "resolve_connection_spec", lambda *_, **__: spec)
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_: session)
    monkeypatch.setattr(aiohttp, "TCPConnector", _connector)
    client = KubeClient("prod")

    await client.connect()
    await client.connect()

    assert len(connectors) == 1
    assert connectors[0]["limit"] == CONNECT_LIMIT
    assert isinstance(connectors[0]["ssl"], ssl.SSLContext)
    assert client._token == _BEARER

    await client.get_json("/api/v1/pods")
    assert session.requests[0].kwargs["headers"] == {"Authorization": f"Bearer {_BEARER}"}

    await client.close(force=True)
    assert session.closed is True
    assert client._session is None


async def test_connect_skips_tls_verification_when_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connectors: list[dict[str, object]] = []

    def _connector(**kwargs: object) -> object:
        connectors.append(kwargs)
        return object()

    monkeypatch.setattr(
        client_module, "resolve_connection_spec", lambda *_, **__: _spec(insecure=True)
    )
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_: _Session())
    monkeypatch.setattr(aiohttp, "TCPConnector", _connector)
    await KubeClient("prod").connect()

    context = connectors[0]["ssl"]
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_NONE
    assert context.check_hostname is False


async def test_connect_and_request_with_basic_auth_sets_authorization_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _Session(_Response(body=b"{}"))
    spec = _spec(auth=BasicAuthSpec(username="admin", password=_CRED))
    monkeypatch.setattr(client_module, "resolve_connection_spec", lambda *_, **__: spec)
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_: session)
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_: object())

    client = KubeClient("prod")
    await client.connect()
    await client.get_json("/api/v1/pods")

    expected = aiohttp.encode_basic_auth("admin", _CRED)
    assert client._basic_auth_header == expected
    assert session.requests[0].kwargs["headers"] == {"Authorization": expected}


def test_write_temp_writes_a_private_file() -> None:
    client = KubeClient("prod")
    path = Path(client._write_temp("PEM-BODY", ".crt"))
    assert path.read_text(encoding="utf-8") == "PEM-BODY"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.suffix == ".crt"
    assert client._cert_files == [str(path)]
    path.unlink()


async def test_close_force_removes_temp_files_but_reusable_close_keeps_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _Session()
    client = _client(monkeypatch, _spec(), session, reusable=True)
    path = client._write_temp("PEM-BODY", ".key")

    await client.close()
    assert _exists(path) is True
    assert session.closed is False

    await client.close(force=True)
    assert _exists(path) is False
    assert session.closed is True
    assert client._cert_files == []


async def test_invalidate_closes_a_reusable_session(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session()
    client = _client(monkeypatch, _spec(), session, reusable=True)
    await client.invalidate()
    assert session.closed is True
    assert client._session is None


def test_ssl_context_defaults_to_verification() -> None:
    context = client_module._ssl_context_for(_spec())
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


async def test_concurrent_connect_under_exec_auth_opens_one_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exec_calls = 0
    sessions: list[_Session] = []

    async def _fake_exec(_spec: ExecAuthSpec) -> tuple[str, None, None, None]:
        nonlocal exec_calls
        exec_calls += 1
        await asyncio.sleep(0)
        return ("tok", None, None, None)

    def _new_session(**_: object) -> _Session:
        session = _Session()
        sessions.append(session)
        return session

    monkeypatch.setattr(
        client_module,
        "resolve_connection_spec",
        lambda *_, **__: _spec(auth=ExecAuthSpec(command="gke-auth")),
    )
    monkeypatch.setattr(client_module, "run_exec_auth", _fake_exec)
    monkeypatch.setattr(aiohttp, "ClientSession", _new_session)
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_: object())

    client = KubeClient("prod")
    await asyncio.gather(client.connect(), client.connect())

    assert exec_calls == 1
    assert len(sessions) == 1
    assert client._session is sessions[0]


async def test_exec_mtls_without_token_skips_reexec_and_cleans_rotated_certs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exec_calls = 0
    loaded_pairs: list[tuple[str, str]] = []

    class _FakeSsl:
        def load_cert_chain(self, cert_path: str, key_path: str) -> None:
            loaded_pairs.append((cert_path, key_path))

    async def _fake_exec(_spec: ExecAuthSpec) -> tuple[None, None, str, str]:
        nonlocal exec_calls
        exec_calls += 1
        return (None, None, f"CERT-{exec_calls}", f"KEY-{exec_calls}")

    session = _Session(
        _Response(body=b"{}"),
        _Response(body=b"{}"),
        _Response(status=401, body=_UNAUTHORIZED),
        _Response(body=b"{}"),
    )
    monkeypatch.setattr(
        client_module,
        "resolve_connection_spec",
        lambda *_, **__: _spec(auth=ExecAuthSpec(command="mtls-plugin")),
    )
    monkeypatch.setattr(client_module, "_ssl_context_for", lambda _s: _FakeSsl())
    monkeypatch.setattr(client_module, "run_exec_auth", _fake_exec)
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_: session)
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_: object())

    client = KubeClient("prod")
    await client.get_json("/api/v1/pods")
    await client.get_json("/api/v1/pods")
    assert exec_calls == 1
    first_pair = list(client._cert_files)
    assert len(first_pair) == 2

    await client.get_json("/api/v1/pods")
    assert exec_calls == 2
    assert all(not _exists(path) for path in first_pair)
    second_pair = list(client._cert_files)
    assert len(second_pair) == 2
    assert all(_exists(path) for path in second_pair)
    assert loaded_pairs == [
        (first_pair[0], first_pair[1]),
        (second_pair[0], second_pair[1]),
    ]

    await client.close(force=True)
    assert all(not _exists(path) for path in second_pair)


@pytest.mark.parametrize(
    "stream_error",
    [aiohttp.ClientError("reset"), TimeoutError("read timeout")],
)
async def test_stream_lines_wraps_midstream_errors_and_releases(
    monkeypatch: pytest.MonkeyPatch, stream_error: Exception
) -> None:
    response = _Response(chunks=[b"first\n"], stream_error=stream_error)
    client = _client(monkeypatch, _spec(), _Session(response))
    stream = client.stream_lines("/api/v1/pods/api-0/log")

    assert await anext(stream) == "first"
    with pytest.raises(KubeApiError, match="stream failed") as caught:
        await anext(stream)

    assert caught.value.status == 0
    assert response.released is True


async def test_exec_auth_runtime_error_surfaces_as_kube_api_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _boom(_spec: ExecAuthSpec) -> tuple[str, None, None, None]:
        raise RuntimeError("plugin crashed")

    monkeypatch.setattr(client_module, "run_exec_auth", _boom)
    client = _client(
        monkeypatch, _spec(auth=ExecAuthSpec(command="broken")), _Session(_Response(body=b"{}"))
    )

    with pytest.raises(KubeApiError, match="plugin crashed") as caught:
        await client.get_json("/api/v1/pods")

    assert caught.value.status == 0
