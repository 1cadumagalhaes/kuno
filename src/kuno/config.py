"""Kuno's on-disk configuration: loading, saving and startup defaults."""

from __future__ import annotations

import json
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from kuno.models import LogMode, StartupConfig

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "kuno" / "config.toml"
DEFAULT_THEME = "system"
DEFAULT_TAIL_LINES = 500

_LOG_MODES: dict[str, LogMode] = {mode.value: mode for mode in LogMode}


@dataclass(slots=True)
class KunoConfig:
    path: Path
    theme: str = DEFAULT_THEME
    wrap_logs: bool = False
    timestamps_enabled: bool = False
    log_mode: LogMode = LogMode.RAW
    tail_lines: int = DEFAULT_TAIL_LINES
    default_context: str | None = None
    default_namespace: str | None = None
    hidden_namespaces: tuple[str, ...] = ()
    hidden_namespaces_by_context: dict[str, tuple[str, ...]] = field(default_factory=dict)
    read_only: bool = False
    read_only_by_context: dict[str, bool] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    favorite_contexts: tuple[str, ...] = ()
    favorite_namespaces: tuple[str, ...] = ()


def effective_hidden_namespaces(config: KunoConfig, context: str | None) -> tuple[str, ...]:
    """Hidden namespaces for ``context``; a per-context override wins even when empty."""
    override = config.hidden_namespaces_by_context.get(context) if context is not None else None
    return config.hidden_namespaces if override is None else override


def effective_read_only(
    config: KunoConfig, context: str | None, *, cli_read_only: bool = False
) -> bool:
    """Effective read-only mode for ``context``; the CLI flag always wins."""
    if cli_read_only:
        return True
    if context is not None and context in config.read_only_by_context:
        return config.read_only_by_context[context]
    return config.read_only


def load_config(path: Path | None = None) -> KunoConfig:
    """Load the config file, falling back to defaults when it is missing or invalid."""
    config_path = DEFAULT_CONFIG_PATH if path is None else path
    try:
        data = _dict(tomllib.loads(config_path.read_text(encoding="utf-8")))
    except (OSError, tomllib.TOMLDecodeError):
        return KunoConfig(path=config_path)
    ui, logs = _dict(data.get("ui")), _dict(data.get("logs"))
    defaults, namespaces = _dict(data.get("defaults")), _dict(data.get("namespaces"))
    safety, contexts = _dict(data.get("safety")), _dict(data.get("contexts"))
    favorites = _dict(data.get("favorites"))
    return KunoConfig(
        path=config_path,
        theme=_text(ui.get("theme")) or DEFAULT_THEME,
        wrap_logs=logs.get("wrap") is True,
        timestamps_enabled=logs.get("timestamps") is True,
        log_mode=_LOG_MODES.get(str(logs.get("mode")).strip().lower(), LogMode.RAW),
        tail_lines=_positive(logs.get("tail_lines"), DEFAULT_TAIL_LINES),
        default_context=_text(defaults.get("context")),
        default_namespace=_text(defaults.get("namespace")),
        hidden_namespaces=_strings(namespaces.get("hidden")),
        hidden_namespaces_by_context=_hidden_overrides(namespaces),
        read_only=safety.get("read_only") is True,
        read_only_by_context=_read_only_overrides(contexts),
        aliases=_aliases(data.get("aliases")),
        favorite_contexts=_unique_strings(favorites.get("contexts")),
        favorite_namespaces=_unique_strings(favorites.get("namespaces")),
    )


def save_config(config: KunoConfig) -> None:
    config.path.parent.mkdir(parents=True, exist_ok=True)
    content = _format_config(config)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=config.path.parent,
        prefix=".kuno-config-",
        suffix=".tmp",
        delete=False,
    ) as handle:
        tmp_path = Path(handle.name)
        try:
            handle.write(content)
        except OSError:
            tmp_path.unlink(missing_ok=True)
            raise
    try:
        tmp_path.replace(config.path)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise


def merge_startup_config(config: KunoConfig, cli_config: StartupConfig) -> StartupConfig:
    """CLI values win over config defaults; blank values count as absent."""
    return StartupConfig(
        context=_text(cli_config.context) or _text(config.default_context),
        namespace=_text(cli_config.namespace) or _text(config.default_namespace),
        all_namespaces=cli_config.all_namespaces,
        read_only=cli_config.read_only,
        kubeconfig=_text(cli_config.kubeconfig),
        initial_view=_text(cli_config.initial_view),
    )


def _format_config(config: KunoConfig) -> str:
    lines = [
        "[ui]",
        f"theme = {_toml_string(config.theme)}",
        "",
        "[logs]",
        f"wrap = {str(config.wrap_logs).lower()}",
        f"timestamps = {str(config.timestamps_enabled).lower()}",
        f"mode = {_toml_string(config.log_mode.value)}",
        f"tail_lines = {config.tail_lines}",
        "",
        "[defaults]",
    ]
    if config.default_context is not None:
        lines.append(f"context = {_toml_string(config.default_context)}")
    if config.default_namespace is not None:
        lines.append(f"namespace = {_toml_string(config.default_namespace)}")
    lines.extend(["", "[namespaces]", f"hidden = {_toml_array(config.hidden_namespaces)}"])
    for context, hidden in config.hidden_namespaces_by_context.items():
        table = f"[namespaces.context_overrides.{_toml_string(context)}]"
        lines.extend(["", table, f"hidden = {_toml_array(hidden)}"])
    if config.read_only:
        lines.extend(["", "[safety]", "read_only = true"])
    for context, read_only in config.read_only_by_context.items():
        table = f"[contexts.{_toml_string(context)}]"
        lines.extend(["", table, f"read_only = {str(read_only).lower()}"])
    if config.aliases:
        lines.append("")
        lines.append("[aliases]")
        lines.extend(
            f"{_toml_string(alias)} = {_toml_string(target)}"
            for alias, target in sorted(config.aliases.items())
        )
    if config.favorite_contexts or config.favorite_namespaces:
        lines.extend(["", "[favorites]"])
        if config.favorite_contexts:
            lines.append(f"contexts = {_toml_array(config.favorite_contexts)}")
        if config.favorite_namespaces:
            lines.append(f"namespaces = {_toml_array(config.favorite_namespaces)}")
    lines.append("")
    return "\n".join(lines)


def _toml_string(value: str) -> str:
    """A TOML basic string: JSON escaping covers every character TOML requires."""
    return json.dumps(value, ensure_ascii=False)


def _toml_array(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(_toml_string(value) for value in values) + "]"


def _dict(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items() if isinstance(key, str)}


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _positive(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return default


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _unique_strings(value: object) -> tuple[str, ...]:
    """Non-blank string list items, stripped and deduplicated in first-seen order."""
    if not isinstance(value, list):
        return ()
    unique: dict[str, None] = {}
    for item in value:
        stripped = item.strip() if isinstance(item, str) else ""
        if stripped:
            unique[stripped] = None
    return tuple(unique)


def _aliases(value: object) -> dict[str, str]:
    """A command alias table: bare lowercase keys mapped to bare non-empty targets."""
    aliases: dict[str, str] = {}
    for key, target in _dict(value).items():
        alias = key.strip().lower()
        expanded = target.strip() if isinstance(target, str) else ""
        if alias and expanded and not any(char.isspace() for char in alias):
            aliases[alias] = expanded
    return aliases


def _hidden_overrides(namespaces: dict[str, object]) -> dict[str, tuple[str, ...]]:
    overrides: dict[str, tuple[str, ...]] = {}
    for context, entry in _dict(namespaces.get("context_overrides")).items():
        table = _dict(entry)
        if isinstance(table.get("hidden"), list):
            overrides[context] = _strings(table.get("hidden"))
    return overrides


def _read_only_overrides(contexts: dict[str, object]) -> dict[str, bool]:
    overrides: dict[str, bool] = {}
    for context, entry in contexts.items():
        value = _dict(entry).get("read_only")
        if isinstance(value, bool):
            overrides[context] = value
    return overrides
