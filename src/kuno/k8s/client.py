"""A small asyncio Kubernetes API client built directly on aiohttp.

One ``aiohttp.ClientSession`` per connection, TLS material and auth strategy resolved
from a kubeconfig, exec/token-file credentials cached until shortly before they expire
and refreshed once on a 401, with JSON, text, delete, patch and streaming primitives.
"""

from __future__ import annotations

import asyncio
import ssl
import tempfile
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, TypeAlias, cast

import aiohttp
import orjson

from kuno.k8s.kubeconfig import (
    BasicAuthSpec,
    ClientCertSpec,
    ExecAuthSpec,
    KubeConnectionSpec,
    TokenAuthSpec,
    resolve_connection_spec,
    run_exec_auth,
)

CONNECT_LIMIT = 32
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30.0, sock_connect=10.0, sock_read=20.0)
SOCK_CONNECT_TIMEOUT = 10.0
TOKEN_REFRESH_MARGIN = timedelta(seconds=60)
TOKEN_FILE_TTL = timedelta(hours=1)
PATCH_CONTENT_TYPE = "application/merge-patch+json"
JSON_CONTENT_TYPE = "application/json"
MAX_ERROR_BODY = 300

WatchEventType: TypeAlias = Literal["ADDED", "MODIFIED", "DELETED", "BOOKMARK", "ERROR"]
_Params: TypeAlias = "Mapping[str, str] | None"
_WATCH_TYPES = frozenset(("ADDED", "MODIFIED", "DELETED", "BOOKMARK", "ERROR"))


class KubeApiError(RuntimeError):
    """A failed Kubernetes API call (HTTP status, or 0 for transport errors)."""

    def __init__(self, message: str, *, status: int, reason: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.reason = reason


@dataclass(frozen=True, slots=True)
class WatchEvent:
    """One event off a Kubernetes watch stream."""

    event_type: WatchEventType
    obj: dict[str, object]


def _mapping(value: object) -> Mapping[str, object]:
    """Zero-copy view of a decoded JSON object (keys are always strings)."""
    if isinstance(value, Mapping):
        return cast("Mapping[str, object]", value)
    return {}


def _json_mapping(body: bytes) -> dict[str, object]:
    try:
        payload: object = orjson.loads(body)
    except orjson.JSONDecodeError as error:
        raise KubeApiError("Kubernetes API returned invalid JSON", status=0) from error
    if not isinstance(payload, dict):
        raise KubeApiError("Kubernetes API returned an unexpected payload", status=0)
    return cast("dict[str, object]", payload)


def _error_payload(body: bytes) -> tuple[str, str]:
    """Extract ``(message, reason)`` from a Kubernetes ``Status`` error body."""
    if not body:
        return "", ""
    text = body.decode("utf-8", errors="replace")[:MAX_ERROR_BODY].strip()
    try:
        payload: object = orjson.loads(body)
    except orjson.JSONDecodeError:
        return text, ""
    details = _mapping(payload)
    message, reason = details.get("message"), details.get("reason")
    return (
        message if isinstance(message, str) and message else text,
        reason if isinstance(reason, str) else "",
    )


def _watch_event(line: str) -> WatchEvent | None:
    try:
        payload: object = orjson.loads(line)
    except orjson.JSONDecodeError:
        return None
    event = _mapping(payload)
    raw_type, obj = event.get("type"), event.get("object")
    if not isinstance(raw_type, str) or raw_type not in _WATCH_TYPES or not isinstance(obj, dict):
        return None
    return WatchEvent(event_type=raw_type, obj=cast("dict[str, object]", obj))


def _now() -> datetime:
    return datetime.now(UTC)


def _remove_files(paths: Iterable[str]) -> None:
    """Best-effort removal of the temp TLS files written for one connection."""
    for path in paths:
        with suppress(OSError):
            Path(path).unlink(missing_ok=True)


def _read_token_file(path: str) -> str | None:
    try:
        token = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token or None


def _ssl_context_for(spec: KubeConnectionSpec) -> ssl.SSLContext:
    """Build the TLS context described by a kubeconfig cluster entry."""
    if spec.insecure_skip_tls_verify:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    if spec.certificate_authority_pem is not None:
        return ssl.create_default_context(cadata=spec.certificate_authority_pem)
    if spec.certificate_authority_file is not None:
        return ssl.create_default_context(cafile=spec.certificate_authority_file)
    return ssl.create_default_context()


class KubeClient:
    """Asynchronous Kubernetes API client for one kubeconfig context."""

    metrics_unavailable_until: float = 0.0

    def __init__(
        self,
        context: str,
        config_file: str | None = None,
        *,
        reusable: bool = False,
    ) -> None:
        self.context = context
        self.config_file = config_file
        self.reusable = reusable
        self.metrics_unavailable_until = 0.0
        self._spec: KubeConnectionSpec | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ssl_context: ssl.SSLContext | None = None
        self._token: str | None = None
        self._token_expiration: datetime | None = None
        self._basic_auth_header: str | None = None
        self._credentials_loaded = False
        self._connect_lock = asyncio.Lock()
        self._auth_lock = asyncio.Lock()
        self._cert_files: list[str] = []

    async def connect(self) -> None:
        """Resolve the kubeconfig and open the HTTP session (idempotent)."""
        if self._session is not None:
            return
        async with self._connect_lock:
            if self._session is not None:
                return
            spec = resolve_connection_spec(self.context, self.config_file)
            self._spec = spec
            self._ssl_context = _ssl_context_for(spec)
            await self._apply_auth(spec)
            connector = aiohttp.TCPConnector(ssl=self._ssl_context, limit=CONNECT_LIMIT)
            self._session = aiohttp.ClientSession(connector=connector, trust_env=True)

    async def invalidate(self) -> None:
        """Drop the session so the next call reconnects from scratch."""
        await self.close(force=True)

    async def close(self, *, force: bool = False) -> None:
        """Close the session and remove temp TLS files (always for ``force``)."""
        if self.reusable and not force:
            return
        session, self._session = self._session, None
        self._spec = self._ssl_context = None
        self._token = self._token_expiration = self._basic_auth_header = None
        self._credentials_loaded = False
        if session is not None:
            with suppress(aiohttp.ClientError, RuntimeError, OSError):
                await session.close()
        _remove_files(self._cert_files)
        self._cert_files.clear()

    async def __aenter__(self) -> KubeClient:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def get_json(self, path: str, *, params: _Params = None) -> dict[str, object]:
        """GET a JSON object from the API server."""
        return _json_mapping(await self._call("GET", path, params=params))

    async def get_text(self, path: str, *, params: _Params = None) -> str:
        """GET a plain-text payload (pod logs, raw manifests)."""
        return (await self._call("GET", path, params=params)).decode("utf-8", errors="replace")

    async def delete(self, path: str) -> None:
        """DELETE a resource; a Kubernetes ``Status`` body is accepted."""
        await self._call("DELETE", path)

    async def patch_json(
        self,
        path: str,
        body: Mapping[str, object],
        *,
        content_type: str = PATCH_CONTENT_TYPE,
    ) -> dict[str, object]:
        """PATCH a resource and return the updated JSON object."""
        data = orjson.dumps(dict(body))
        return _json_mapping(await self._call("PATCH", path, data=data, content_type=content_type))

    async def post_json(
        self,
        path: str,
        body: Mapping[str, object],
        *,
        content_type: str = JSON_CONTENT_TYPE,
    ) -> dict[str, object]:
        """POST a JSON object to the API server and return the created JSON object."""
        data = orjson.dumps(dict(body))
        return _json_mapping(await self._call("POST", path, data=data, content_type=content_type))

    async def stream_lines(
        self, path: str, *, params: _Params = None, read_timeout: float = 60.0
    ) -> AsyncIterator[str]:
        """Stream a long-lived response line by line (logs, watch)."""
        timeout = aiohttp.ClientTimeout(
            total=None, sock_connect=SOCK_CONNECT_TIMEOUT, sock_read=read_timeout
        )
        response = await self._open("GET", path, params=params, client_timeout=timeout)
        try:
            if response.status >= 400:
                self._raise_for_status(
                    response.status, response.reason, await self._read_body(response)
                )
            try:
                async for raw in response.content:
                    yield raw.decode("utf-8", errors="replace").rstrip("\r\n")
            except (aiohttp.ClientError, TimeoutError) as error:
                raise KubeApiError(f"Kubernetes API stream failed: {error}", status=0) from error
        finally:
            response.release()

    async def watch(
        self,
        path: str,
        *,
        resource_version: str,
        params: _Params = None,
        read_timeout: float = 60.0,
    ) -> AsyncIterator[WatchEvent]:
        """Stream typed watch events for one collection."""
        watch_params = {
            "watch": "true",
            "allowWatchBookmarks": "true",
            "resourceVersion": resource_version,
        }
        if params is not None:
            watch_params.update(params)
        async for line in self.stream_lines(path, params=watch_params, read_timeout=read_timeout):
            event = None if not line else _watch_event(line)
            if event is not None:
                yield event

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: _Params = None,
        data: bytes | None = None,
        content_type: str | None = None,
    ) -> bytes:
        response = await self._open(
            method,
            path,
            params=params,
            client_timeout=REQUEST_TIMEOUT,
            data=data,
            content_type=content_type,
        )
        try:
            body = await self._read_body(response)
        finally:
            response.release()
        self._raise_for_status(response.status, response.reason, body)
        return body

    async def _open(
        self,
        method: str,
        path: str,
        *,
        params: _Params,
        client_timeout: aiohttp.ClientTimeout,
        data: bytes | None = None,
        content_type: str | None = None,
    ) -> aiohttp.ClientResponse:
        """Send the request, retrying once with fresh credentials after a 401."""
        for attempt in range(2):
            session = await self._session_or_connect()
            headers = await self._auth_headers()
            if content_type is not None:
                headers["Content-Type"] = content_type
            try:
                response = await session.request(
                    method,
                    self._url(path),
                    params=params,
                    headers=headers,
                    data=data,
                    proxy=None if self._spec is None else self._spec.proxy_url,
                    timeout=client_timeout,
                )
            except (aiohttp.ClientError, TimeoutError) as error:
                raise KubeApiError(f"Kubernetes API request failed: {error}", status=0) from error
            auth = None if self._spec is None else self._spec.auth
            if (
                response.status != 401
                or attempt
                or not isinstance(auth, ExecAuthSpec | TokenAuthSpec)
            ):
                return response
            response.release()
            self._token = self._token_expiration = None
            self._credentials_loaded = False
        raise KubeApiError("Kubernetes API rejected the credentials", status=401)

    async def _session_or_connect(self) -> aiohttp.ClientSession:
        await self.connect()
        session = self._session
        if session is None:
            raise KubeApiError("Kubernetes client is not connected", status=0)
        return session

    def _url(self, path: str) -> str:
        server = "" if self._spec is None else self._spec.server.rstrip("/")
        return f"{server}{path}"

    async def _read_body(self, response: aiohttp.ClientResponse) -> bytes:
        try:
            return await response.read()
        except (aiohttp.ClientError, TimeoutError) as error:
            raise KubeApiError(
                f"Kubernetes API response failed: {error}", status=response.status
            ) from error

    def _raise_for_status(self, status: int, reason: str | None, body: bytes) -> None:
        if status < 400:
            return
        message, api_reason = _error_payload(body)
        fallback = f"HTTP {status}" if reason is None else reason
        raise KubeApiError(message or fallback, status=status, reason=api_reason or fallback)

    async def _auth_headers(self) -> dict[str, str]:
        if self._basic_auth_header is not None:
            return {"Authorization": self._basic_auth_header}
        auth = None if self._spec is None else self._spec.auth
        if self._expired() and isinstance(auth, ExecAuthSpec | TokenAuthSpec):
            async with self._auth_lock:
                if self._expired():
                    await self._refresh_token(auth)
        return {} if self._token is None else {"Authorization": f"Bearer {self._token}"}

    def _expired(self) -> bool:
        if not self._credentials_loaded:
            return True
        expiration = self._token_expiration
        return expiration is not None and _now() >= expiration - TOKEN_REFRESH_MARGIN

    async def _refresh_token(self, auth: ExecAuthSpec | TokenAuthSpec) -> None:
        if isinstance(auth, ExecAuthSpec):
            try:
                token, expiration, certificate_pem, key_pem = await run_exec_auth(auth)
            except RuntimeError as error:
                raise KubeApiError(str(error), status=0) from error
            self._token, self._token_expiration, self._credentials_loaded = (
                token,
                expiration,
                True,
            )
            if certificate_pem is not None and key_pem is not None:
                self._client_cert(certificate_pem, None, key_pem, None)
            return
        token = auth.token if auth.token_file is None else _read_token_file(auth.token_file)
        if token is not None:
            self._token, self._token_expiration = token, _now() + TOKEN_FILE_TTL
        self._credentials_loaded = True

    async def _apply_auth(self, spec: KubeConnectionSpec) -> None:
        auth = spec.auth
        if isinstance(auth, ExecAuthSpec | TokenAuthSpec):
            await self._refresh_token(auth)
        elif isinstance(auth, ClientCertSpec):
            self._client_cert(
                auth.certificate_pem, auth.certificate_file, auth.key_pem, auth.key_file
            )
        elif isinstance(auth, BasicAuthSpec):
            self._basic_auth_header = aiohttp.encode_basic_auth(auth.username, auth.password)

    def _client_cert(
        self,
        certificate_pem: str | None,
        certificate_file: str | None,
        key_pem: str | None,
        key_file: str | None,
    ) -> None:
        """Load inline (as 0600 temp files) or on-disk client TLS material."""
        context = self._ssl_context
        if context is None:
            return
        previous = list(self._cert_files)
        if certificate_pem is not None or key_pem is not None:
            self._cert_files.clear()
        cert_path = certificate_file
        if certificate_pem is not None:
            cert_path = self._write_temp(certificate_pem, ".crt")
        key_path = key_file
        if key_pem is not None:
            key_path = self._write_temp(key_pem, ".key")
        if cert_path is not None and key_path is not None:
            context.load_cert_chain(cert_path, key_path)
        if certificate_pem is not None or key_pem is not None:
            _remove_files(previous)

    def _write_temp(self, text: str, suffix: str) -> str:
        """Write PEM material to a 0600 temp file that ``close()`` removes."""
        with tempfile.NamedTemporaryFile(
            mode="w", prefix="kuno-", suffix=suffix, encoding="utf-8", delete=False
        ) as handle:
            handle.write(text)
            path = handle.name
        self._cert_files.append(path)
        return path
