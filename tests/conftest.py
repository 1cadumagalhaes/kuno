"""Global pytest fixtures isolating XDG cache and kubeconfig per test."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from tests.fakes import SAMPLE_KUBECONFIG_YAML

from kuno.k8s import kubeconfig

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture(autouse=True)
def mock_kube_config(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_list_kube_config_contexts(*, config_file: str | None = None):  # type: ignore[no-untyped-def]
        return (
            [{"name": "prod", "context": {"cluster": "prod-cluster", "namespace": "payments"}}],
            "prod",
        )

    monkeypatch.setattr(
        "kuno.k8s.config._list_kube_config_contexts",
        fake_list_kube_config_contexts,
    )


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Isolate XDG cache and KUBECONFIG so tests never read user files."""
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    kubeconfig_path = tmp_path / "kubeconfig.yaml"
    kubeconfig_path.write_text(SAMPLE_KUBECONFIG_YAML, encoding="utf-8")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig_path))
    kubeconfig._KUBECONFIG_CACHE.clear()
    try:
        yield kubeconfig_path
    finally:
        kubeconfig._KUBECONFIG_CACHE.clear()
