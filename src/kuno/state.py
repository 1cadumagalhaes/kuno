"""Per-context UI memory, cached under the XDG cache directory."""

from __future__ import annotations

import os
from pathlib import Path

import orjson

CACHE_APP_DIR = "kuno"
STATE_FILENAME = "state.json"


def state_path() -> Path:
    """Return the path to kuno's cached state file (XDG cache dir)."""
    cache_home = os.environ.get("XDG_CACHE_HOME")
    base = Path.home() / ".cache"
    if cache_home is not None and cache_home != "":
        base = Path(cache_home)
    return base / CACHE_APP_DIR / STATE_FILENAME


class KunoState:
    """Per-context UI memory, cached to disk under ~/.cache/kuno."""

    def __init__(self, *, path: Path | None = None) -> None:
        self.path = path if path is not None else state_path()
        self.namespaces: dict[str, str] = {}
        self._load()

    def namespace_for(self, context: str) -> str | None:
        return self.namespaces.get(context)

    def remember_namespace(self, context: str, namespace: str) -> None:
        self.namespaces[context] = namespace
        self.save()

    def save(self) -> None:
        payload = {"namespaces": self.namespaces}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2))
        except OSError:
            return

    def _load(self) -> None:
        try:
            raw = self.path.read_bytes()
        except OSError:
            return
        try:
            payload: object = orjson.loads(raw)
        except ValueError:
            return
        if not isinstance(payload, dict):
            return
        self.namespaces = _string_map(payload.get("namespaces"))


def _string_map(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        key: item for key, item in value.items() if isinstance(key, str) and isinstance(item, str)
    }
