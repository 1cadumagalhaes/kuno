"""Tests for the lightweight JSONPath evaluator and printer column formatter."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from kuno.k8s.jsonpath import eval_jsonpath, format_printer_value

_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)

_SAMPLE: dict[str, object] = {
    "metadata": {
        "name": "example",
        "creationTimestamp": "2026-12-20T10:00:00Z",
        "labels": {"app.kubernetes.io/name": "kuno-demo"},
    },
    "spec": {
        "replicas": 3,
        "enabled": True,
        "rules": [
            {"host": "a.example.com"},
            {"host": "b.example.com"},
        ],
        "containers": [
            {"name": "app"},
            {"name": "sidecar"},
        ],
        "emptyList": [],
        "emptyDict": {},
        "emptyString": "",
    },
    "status": {
        "phase": "Active",
        "conditions": [
            {"type": "Ready", "status": "True", "reason": "AllGood"},
            {"type": "Synced", "status": "False", "reason": "OutOfSync"},
        ],
        "pools": [
            {"name": "primary", "replicas": 2, "ready": True},
            {"name": "canary", "replicas": 0, "ready": False},
        ],
    },
}


def test_eval_jsonpath_dot_paths_and_dollar_prefix() -> None:
    assert eval_jsonpath(_SAMPLE, ".status.phase") == "Active"
    assert eval_jsonpath(_SAMPLE, "$.metadata.name") == "example"
    assert eval_jsonpath(_SAMPLE, "spec.replicas") == 3
    assert eval_jsonpath(_SAMPLE, ".spec.enabled") is True


def test_eval_jsonpath_array_index() -> None:
    assert eval_jsonpath(_SAMPLE, ".spec.rules[0].host") == "a.example.com"
    assert eval_jsonpath(_SAMPLE, ".spec.rules[1].host") == "b.example.com"
    assert eval_jsonpath(_SAMPLE, ".spec.rules[99].host") is None


def test_eval_jsonpath_wildcard_joins_scalars() -> None:
    assert eval_jsonpath(_SAMPLE, ".spec.containers[*].name") == "app,sidecar"
    assert eval_jsonpath(_SAMPLE, ".spec.rules[*].host") == "a.example.com,b.example.com"
    assert eval_jsonpath(_SAMPLE, ".spec.emptyList[*].name") is None


def test_eval_jsonpath_condition_filter_single_and_double_quotes() -> None:
    assert eval_jsonpath(_SAMPLE, '.status.conditions[?(@.type=="Ready")].status') == "True"
    assert eval_jsonpath(_SAMPLE, ".status.conditions[?(@.type=='Synced')].status") == "False"
    assert eval_jsonpath(_SAMPLE, '.status.conditions[?(@.type=="Missing")].status') is None


def test_eval_jsonpath_outer_braces_and_unmatched_rejection() -> None:
    assert eval_jsonpath(_SAMPLE, "{.status.phase}") == "Active"
    assert eval_jsonpath(_SAMPLE, "{ .metadata.name }") == "example"
    assert eval_jsonpath(_SAMPLE, "{.metadata.labels['app.kubernetes.io/name']}") == "kuno-demo"
    assert eval_jsonpath(_SAMPLE, "{.status.phase") is None
    assert eval_jsonpath(_SAMPLE, ".status.phase}") is None
    assert eval_jsonpath(_SAMPLE, "{}") is None


def test_eval_jsonpath_quoted_keys_and_escaped_dots() -> None:
    assert eval_jsonpath(_SAMPLE, ".metadata.labels['app.kubernetes.io/name']") == "kuno-demo"
    assert eval_jsonpath(_SAMPLE, '.metadata.labels["app.kubernetes.io/name"]') == "kuno-demo"
    assert eval_jsonpath(_SAMPLE, r".metadata.labels.app\.kubernetes\.io/name") == "kuno-demo"
    assert eval_jsonpath(_SAMPLE, r".metadata.labels['missing.key']") is None


def test_eval_jsonpath_unquoted_scalar_filters() -> None:
    assert eval_jsonpath(_SAMPLE, ".status.pools[?(@.replicas==2)].name") == "primary"
    assert eval_jsonpath(_SAMPLE, ".status.pools[?(@.replicas==0)].name") == "canary"
    assert eval_jsonpath(_SAMPLE, ".status.pools[?(@.ready==true)].name") == "primary"
    assert eval_jsonpath(_SAMPLE, ".status.pools[?(@.ready==false)].name") == "canary"
    assert eval_jsonpath(_SAMPLE, ".status.pools[?(@.replicas==9)].name") is None


@pytest.mark.parametrize(
    "expr",
    [
        "",
        "   ",
        ".status..phase",
        ".spec.rules[abc].host",
        ".spec.rules[0",
        ".status.conditions[?(bad)].status",
        ".missing.path",
        ".metadata.name.deep",
        ".metadata.name[0]",
    ],
)
def test_eval_jsonpath_handles_malformed_and_missing_paths(expr: str) -> None:
    assert eval_jsonpath(_SAMPLE, expr) is None


def test_format_printer_value() -> None:
    assert format_printer_value("2026-12-20T10:00:00Z", "date", _NOW) == "2h"
    assert format_printer_value("not-a-date", "date", _NOW) == "-"
    assert format_printer_value(None, "string", _NOW) == "-"
    assert format_printer_value("", "string", _NOW) == "-"
    assert format_printer_value([], "string", _NOW) == "-"
    assert format_printer_value({}, "string", _NOW) == "-"
    assert format_printer_value(True, "boolean", _NOW) == "true"
    assert format_printer_value(False, "boolean", _NOW) == "false"
    assert format_printer_value(42, "integer", _NOW) == "42"
    assert format_printer_value(["a", "", None, "b"], "string", _NOW) == "a,b"
    assert format_printer_value({"k": "v"}, "string", _NOW) == "k=v"
