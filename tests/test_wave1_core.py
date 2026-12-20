"""Tests for Wave 1 Stage 1 core contracts (v0.4)."""

from __future__ import annotations

import base64
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from kuno.ext import (
    ActionContext,
    CustomRow,
    ExtraColumn,
    ExtraResourceSpec,
    ResourceApiSpec,
    get_registry,
    reset_registry,
)
from kuno.k8s.resources import (
    RESOURCE_SPECS,
    container_rows,
    decode_secret_entries,
    dump_resource_yaml,
    format_configmap_entries,
    get_resource_yaml,
    list_resources,
    parse_row,
    read_pod_logs,
    render_row_details,
)
from kuno.models import (
    ConfigMapRow,
    ContainerRow,
    DeploymentRow,
    ExplorerView,
    PodRow,
    PodSource,
    PvcRow,
    SecretRow,
    ServiceRow,
    StatefulSetRow,
)

_ARGO_WF_SRC = str(Path(__file__).resolve().parents[1] / "packages" / "kuno-argo-workflows" / "src")
if _ARGO_WF_SRC not in sys.path:
    sys.path.insert(0, _ARGO_WF_SRC)

from kuno_argo_workflows import register as register_argo  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping, Sequence

    from kuno.k8s.client import WatchEvent

_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
_CREATED = "2026-01-01T11:55:00Z"


class _FakeClient:
    def __init__(
        self,
        responses: dict[str, dict[str, object]] | None = None,
        text_response: str = "",
    ) -> None:
        self.metrics_unavailable_until = 0.0
        self._responses = responses or {}
        self._text = text_response
        self.calls: list[tuple[str, Mapping[str, str] | None]] = []

    async def get_json(
        self, path: str, *, params: Mapping[str, str] | None = None
    ) -> dict[str, object]:
        self.calls.append((path, params))
        return self._responses.get(path, {"metadata": {"resourceVersion": "1"}, "items": []})

    async def get_text(self, path: str, *, params: Mapping[str, str] | None = None) -> str:
        self.calls.append((path, params))
        return self._text

    async def delete(self, path: str) -> None:
        raise NotImplementedError

    async def patch_json(
        self, path: str, body: Mapping[str, object], *, content_type: str = ""
    ) -> dict[str, object]:
        raise NotImplementedError

    async def post_json(
        self, path: str, body: Mapping[str, object], *, content_type: str = ""
    ) -> dict[str, object]:
        raise NotImplementedError

    def stream_lines(
        self, path: str, *, params: Mapping[str, str] | None = None, read_timeout: float = 0.0
    ) -> AsyncIterator[str]:
        raise NotImplementedError

    def watch(
        self,
        path: str,
        *,
        resource_version: str,
        params: Mapping[str, str] | None = None,
        read_timeout: float = 0.0,
    ) -> AsyncIterator[WatchEvent]:
        raise NotImplementedError


def test_configmap_spec_parsing_and_detail_fields() -> None:
    spec = RESOURCE_SPECS[ExplorerView.CONFIGMAPS]
    assert spec.api_prefix == "/api/v1"
    assert spec.plural == "configmaps"
    assert spec.k8s_kind == "ConfigMap"

    raw: dict[str, object] = {
        "metadata": {"name": "app-cfg", "namespace": "core", "creationTimestamp": _CREATED},
        "data": {"A": "1", "B": "2"},
        "binaryData": {"blob": base64.b64encode(b"abc").decode()},
        "immutable": True,
    }
    row = parse_row(ExplorerView.CONFIGMAPS, raw, now=_NOW)
    assert isinstance(row, ConfigMapRow)
    assert row.name == "app-cfg"
    assert row.namespace == "core"
    assert row.data_items == 3
    assert row.immutable is True
    assert row.age_seconds == 300

    details = render_row_details(row)
    assert "configmap/app-cfg" in details
    assert "data items  3" in details
    assert "immutable   yes" in details
    assert "age         5m" in details


def test_namespace_populated_on_all_namespaced_rows() -> None:
    meta = {"name": "res", "namespace": "payments", "creationTimestamp": _CREATED}

    pod = parse_row(ExplorerView.PODS, {"metadata": meta, "spec": {"containers": []}}, now=_NOW)
    assert isinstance(pod, PodRow)
    assert pod.namespace == "payments"

    container = parse_row(
        ExplorerView.CONTAINERS,
        {"metadata": meta, "spec": {"containers": [{"name": "app", "image": "img"}]}},
        now=_NOW,
    )
    assert isinstance(container, ContainerRow)
    assert container.namespace == "payments"

    deploy = parse_row(ExplorerView.DEPLOYMENTS, {"metadata": meta}, now=_NOW)
    assert isinstance(deploy, DeploymentRow)
    assert deploy.namespace == "payments"

    sts = parse_row(ExplorerView.STATEFULSETS, {"metadata": meta}, now=_NOW)
    assert isinstance(sts, StatefulSetRow)
    assert sts.namespace == "payments"

    svc = parse_row(ExplorerView.SERVICES, {"metadata": meta}, now=_NOW)
    assert isinstance(svc, ServiceRow)
    assert svc.namespace == "payments"

    pvc = parse_row(ExplorerView.PVC, {"metadata": meta}, now=_NOW)
    assert isinstance(pvc, PvcRow)
    assert pvc.namespace == "payments"

    secret = parse_row(ExplorerView.SECRETS, {"metadata": meta}, now=_NOW)
    assert isinstance(secret, SecretRow)
    assert secret.namespace == "payments"

    cm = parse_row(ExplorerView.CONFIGMAPS, {"metadata": meta}, now=_NOW)
    assert isinstance(cm, ConfigMapRow)
    assert cm.namespace == "payments"


def test_pod_init_and_ephemeral_containers() -> None:
    raw: dict[str, object] = {
        "metadata": {"name": "api-0", "namespace": "web", "creationTimestamp": _CREATED},
        "spec": {
            "containers": [{"name": "app", "image": "app:1"}],
            "initContainers": [{"name": "migrate", "image": "init:1"}],
            "ephemeralContainers": [{"name": "dbg", "image": "busybox"}],
        },
        "status": {
            "phase": "Running",
            "containerStatuses": [
                {
                    "name": "app",
                    "ready": True,
                    "restartCount": 1,
                    "state": {"running": {"startedAt": _CREATED}},
                }
            ],
            "initContainerStatuses": [
                {
                    "name": "migrate",
                    "ready": True,
                    "restartCount": 0,
                    "state": {"terminated": {"exitCode": 0}},
                }
            ],
            "ephemeralContainerStatuses": [
                {
                    "name": "dbg",
                    "ready": False,
                    "restartCount": 0,
                    "state": {"running": {"startedAt": _CREATED}},
                }
            ],
        },
    }

    pod = parse_row(ExplorerView.PODS, raw, now=_NOW)
    assert isinstance(pod, PodRow)
    assert pod.containers == ("app",)
    assert pod.init_containers == ("migrate",)
    assert pod.ephemeral_containers == ("dbg",)
    assert pod.namespace == "web"

    rows = container_rows(raw)
    assert [(r.name, r.container_kind, r.state, r.ready, r.namespace) for r in rows] == [
        ("app", "container", "Running", True, "web"),
        ("migrate", "init", "Terminated", True, "web"),
        ("dbg", "ephemeral", "Running", False, "web"),
    ]

    source = PodSource(
        pod_name="api-0",
        all_containers=pod.containers,
        init_containers=pod.init_containers,
        ephemeral_containers=pod.ephemeral_containers,
    )
    assert source.init_containers == ("migrate",)
    assert source.ephemeral_containers == ("dbg",)


@pytest.mark.asyncio
async def test_list_resources_all_namespaces_metrics_and_raw_keys() -> None:
    pod_a: dict[str, object] = {
        "metadata": {"name": "api-0", "namespace": "ns-a", "creationTimestamp": _CREATED},
        "spec": {"containers": [{"name": "app"}]},
        "status": {"phase": "Running"},
    }
    pod_b: dict[str, object] = {
        "metadata": {"name": "api-0", "namespace": "ns-b", "creationTimestamp": _CREATED},
        "spec": {"containers": [{"name": "app"}]},
        "status": {"phase": "Running"},
    }
    client = _FakeClient(
        responses={
            "/api/v1/pods": {"metadata": {"resourceVersion": "42"}, "items": [pod_a, pod_b]},
            "/apis/metrics.k8s.io/v1beta1/pods": {
                "items": [
                    {
                        "metadata": {"name": "api-0", "namespace": "ns-a"},
                        "containers": [{"name": "app", "usage": {"cpu": "100m", "memory": "1Mi"}}],
                    },
                    {
                        "metadata": {"name": "api-0", "namespace": "ns-b"},
                        "containers": [{"name": "app", "usage": {"cpu": "250m", "memory": "2Mi"}}],
                    },
                ]
            },
        }
    )

    result = await list_resources(client, ExplorerView.PODS, None)

    assert len(result.items) == 2
    row_a, row_b = result.items
    assert isinstance(row_a, PodRow)
    assert isinstance(row_b, PodRow)
    assert row_a.namespace == "ns-a"
    assert row_a.cpu_use_m == 100
    assert row_b.namespace == "ns-b"
    assert row_b.cpu_use_m == 250
    assert set(result.raw_by_key) == {"ns-a/api-0", "ns-b/api-0"}
    assert result.raw_by_key["ns-a/api-0"] == pod_a
    assert result.raw_by_key["ns-b/api-0"] == pod_b
    paths = [path for path, _ in client.calls]
    assert "/api/v1/pods" in paths
    assert "/apis/metrics.k8s.io/v1beta1/pods" in paths


@pytest.mark.asyncio
async def test_list_resources_extra_list_params_and_list_rows() -> None:
    reset_registry(disable_discovery=True)
    try:

        def _list_rows(items: Sequence[Mapping[str, object]], _now: datetime) -> list[CustomRow]:
            return [
                CustomRow(
                    name=f"agg-{len(items)}",
                    kind="widget",
                    namespace="ns-x",
                    cells={"count": str(len(items))},
                    raw={"count": len(items)},
                )
            ]

        spec = ExtraResourceSpec(
            view_id="test:widgets",
            title="Widgets",
            singular="widget",
            api_spec=ResourceApiSpec(
                "/apis/example.io/v1",
                "widgets",
                "Widget",
                list_params=(("labelSelector", "app=demo"),),
            ),
            columns=(ExtraColumn("Count", "count"),),
            parse_row=lambda _raw, _now: None,
            command="widgets",
            list_rows=_list_rows,
        )
        get_registry().register(spec)

        client = _FakeClient(
            responses={
                "/apis/example.io/v1/widgets": {
                    "metadata": {"resourceVersion": "9"},
                    "items": [{"metadata": {"name": "a"}}, {"metadata": {"name": "b"}}],
                }
            }
        )
        result = await list_resources(client, "test:widgets", None)

        assert client.calls == [("/apis/example.io/v1/widgets", {"labelSelector": "app=demo"})]
        assert len(result.items) == 1
        assert isinstance(result.items[0], CustomRow)
        assert result.items[0].name == "agg-2"
        assert result.raw_by_key == {"ns-x/agg-2": {"count": 2}}
    finally:
        reset_registry(disable_discovery=False)


@pytest.mark.asyncio
async def test_read_pod_logs_previous_flag() -> None:
    client = _FakeClient(text_response="boom\n")

    assert await read_pod_logs(client, "web", "api-0") == "boom\n"
    assert await read_pod_logs(client, "web", "api-0", previous=True) == "boom\n"

    assert client.calls[0][1] is not None
    assert "previous" not in client.calls[0][1]
    assert client.calls[1][1] is not None
    assert client.calls[1][1]["previous"] == "true"


@pytest.mark.asyncio
async def test_dump_and_get_resource_yaml_strip_managed_fields_without_mutation() -> None:
    raw: dict[str, object] = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "cfg",
            "managedFields": [{"manager": "kubectl"}],
        },
        "data": {"k": "v"},
    }

    full = dump_resource_yaml(raw)
    stripped = dump_resource_yaml(raw, strip_managed_fields=True)

    assert "managedFields" in full
    assert "managedFields" not in stripped
    assert isinstance(raw["metadata"], dict)
    assert "managedFields" in raw["metadata"]

    client = _FakeClient(responses={"/api/v1/namespaces/default/configmaps/cfg": raw})
    fetched = await get_resource_yaml(
        client, ExplorerView.CONFIGMAPS, "default", "cfg", strip_managed_fields=True
    )
    assert "managedFields" not in fetched
    assert "managedFields" in raw["metadata"]


def test_decode_secret_entries() -> None:
    raw: dict[str, object] = {
        "data": {
            "a_text": base64.b64encode(b"hello").decode(),
            "b_bin": base64.b64encode(b"\xff\xfe\x00").decode(),
            "c_bad": "not-valid-base64!!!",
            "d_both": base64.b64encode(b"from-data").decode(),
        },
        "stringData": {
            "d_both": "from-string-data",
            "e_plain": "plain-secret",
        },
    }

    assert decode_secret_entries(raw) == [
        ("a_text", "hello", False),
        ("b_bin", "<binary: 3 bytes>", True),
        ("c_bad", "<invalid base64>", True),
        ("d_both", "from-data", False),
        ("e_plain", "plain-secret", False),
    ]


def test_format_configmap_entries() -> None:
    raw: dict[str, object] = {
        "data": {"a_cfg": "value", "c_both": "text-wins"},
        "binaryData": {
            "b_bin": base64.b64encode(b"12345").decode(),
            "c_both": base64.b64encode(b"ignored").decode(),
            "d_bad": "abc!",
        },
    }

    assert format_configmap_entries(raw) == [
        ("a_cfg", "value", False),
        ("b_bin", "<binary: 5 bytes>", True),
        ("c_both", "text-wins", False),
        ("d_bad", "<binary: 4 bytes>", True),
    ]


def test_argo_workflows_logs_action_is_non_mutating_and_action_context_defaults() -> None:
    reset_registry(disable_discovery=True)
    try:
        register_argo(get_registry())
        wf = get_registry().get_view("argo-workflows:workflows")
        assert wf is not None
        logs_action = next(action for action in wf.actions if action.key == "l")
        assert logs_action.mutating is False

        ctx = ActionContext(
            client=_FakeClient(),
            namespace="ns",
            name="wf-1",
            raw={},
            row=CustomRow(name="wf-1", kind="workflow"),
            navigate=lambda view, select_name=None: None,
            open_logs=lambda _s: None,
            notify=lambda _m, _s: None,
        )
        assert ctx.open_text is None
        assert ctx.context == ""
        assert ctx.read_only is False
    finally:
        reset_registry(disable_discovery=False)
