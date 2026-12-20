"""Public plugin SDK for kuno extras and generic CRD views."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Protocol, cast

from kuno.k8s.jsonpath import eval_jsonpath, format_printer_value
from kuno.k8s.quantities import format_age, parse_iso_age_seconds
from kuno.models import CustomRow, ViewId

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from kuno.k8s.resources import KubeTransport
    from kuno.models import LogSource
    from kuno.ui.registry import Capability

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "kuno.extras"
DEFAULT_EXTRA_CAPS: frozenset[Capability] = frozenset({"delete", "describe", "yaml", "events"})
_MAX_PRINTER_COLUMNS = 6
_SLUG_RE = re.compile(r"[^a-z0-9]+")

__all__ = [
    "DEFAULT_EXTRA_CAPS",
    "ENTRY_POINT_GROUP",
    "ActionContext",
    "CustomRow",
    "ExtraColumn",
    "ExtraRegistry",
    "ExtraResourceSpec",
    "ResourceAction",
    "ResourceApiSpec",
    "age_seconds",
    "as_map",
    "as_seq",
    "build_generic_crd_spec",
    "condition_field",
    "format_age",
    "get_registry",
    "load_extras",
    "nested",
    "reset_registry",
    "short",
    "text",
]


class NavigateFn(Protocol):
    """Callback passed to extra handlers to switch views."""

    def __call__(self, view: ViewId, select_name: str | None = None) -> None: ...


@dataclass(frozen=True, slots=True)
class ResourceApiSpec:
    """How one explorer view maps onto the Kubernetes API."""

    api_prefix: str
    plural: str
    k8s_kind: str
    namespaced: bool = True
    watchable: bool = True
    deletable: bool = True
    restartable: bool = False
    list_params: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ExtraColumn:
    """One table column declared by an extra view or generic CRD."""

    title: str
    key: str
    sortable: bool = False


@dataclass(frozen=True, slots=True)
class ActionContext:
    """Context handed to custom extra action and ``on_select`` handlers."""

    client: KubeTransport
    namespace: str
    name: str
    raw: Mapping[str, object]
    row: CustomRow
    navigate: NavigateFn
    open_logs: Callable[[LogSource], None]
    notify: Callable[[str, str], None]
    open_text: Callable[[str, str, str], None] | None = None
    context: str = ""
    read_only: bool = False


@dataclass(frozen=True, slots=True)
class ResourceAction:
    """A custom key/command action contributed by an extra view."""

    key: str
    label: str
    handler: Callable[[ActionContext], Awaitable[str | None]]
    command: str | None = None
    confirm_title: str | None = None
    confirm_message: str | None = None
    refresh_after: bool = True
    mutating: bool = True


@dataclass(frozen=True, slots=True)
class ExtraResourceSpec:
    """Declarative specification for a plugin-provided or generic CRD view."""

    view_id: str
    title: str
    singular: str
    api_spec: ResourceApiSpec
    columns: tuple[ExtraColumn, ...]
    parse_row: Callable[[Mapping[str, object], datetime], CustomRow | None]
    command: str
    aliases: tuple[str, ...] = ()
    description: str = ""
    capabilities: frozenset[Capability] = DEFAULT_EXTRA_CAPS
    actions: tuple[ResourceAction, ...] = ()
    on_select: Callable[[ActionContext], Awaitable[str | None]] | None = None
    group_name: str = ""
    list_rows: Callable[[Sequence[Mapping[str, object]], datetime], list[CustomRow]] | None = None


def as_map(value: object) -> Mapping[str, object]:
    """Zero-copy view of a decoded JSON object."""
    if isinstance(value, dict):
        return cast("Mapping[str, object]", value)
    return {}


def as_seq(value: object) -> list[object]:
    """Zero-copy view of a decoded JSON array."""
    if isinstance(value, list):
        return cast("list[object]", value)
    return []


def nested(obj: object, *keys: str) -> object:
    """Walk nested mapping keys, yielding ``None`` when any step is missing."""
    current = obj
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def text(value: object, default: str = "-") -> str:
    """Return a non-empty string value, or ``default``."""
    return value if isinstance(value, str) and value else default


def short(value: str, limit: int) -> str:
    """Truncate ``value`` with an ellipsis when longer than ``limit``."""
    return value if len(value) <= limit else f"{value[: limit - 3]}..."


def age_seconds(raw: Mapping[str, object], now: datetime) -> int | None:
    """Age in seconds from ``metadata.creationTimestamp``."""
    return parse_iso_age_seconds(nested(raw, "metadata", "creationTimestamp"), now)


def condition_field(raw: Mapping[str, object], cond_type: str, field: str = "status") -> str | None:
    """Return a string field from the first matching entry in ``status.conditions``."""
    for entry in as_seq(nested(raw, "status", "conditions")):
        cond = as_map(entry)
        if cond.get("type") == cond_type:
            value = cond.get(field)
            return value if isinstance(value, str) and value else None
    return None


def preferred_crd_version(versions: list[object]) -> Mapping[str, object] | None:
    """Pick the storage+served version of a CRD, else first served, else first named."""
    first_served: Mapping[str, object] | None = None
    first_named: Mapping[str, object] | None = None
    for entry in versions:
        version = as_map(entry)
        name = version.get("name")
        if not isinstance(name, str) or not name:
            continue
        if first_named is None:
            first_named = version
        if version.get("served") is True:
            if version.get("storage") is True:
                return version
            if first_served is None:
                first_served = version
    return first_served if first_served is not None else first_named


@dataclass(frozen=True, slots=True)
class _RegistrySnapshot:
    extras: dict[str, ExtraResourceSpec]
    commands: dict[str, ExtraResourceSpec]
    actions: dict[str, tuple[ExtraResourceSpec, ResourceAction]]


class ExtraRegistry:
    """Registry holding installed extra views and ephemeral generic CRD views."""

    def __init__(self) -> None:
        self._extras: dict[str, ExtraResourceSpec] = {}
        self._dynamic: dict[str, ExtraResourceSpec] = {}
        self._commands: dict[str, ExtraResourceSpec] = {}
        self._actions: dict[str, tuple[ExtraResourceSpec, ResourceAction]] = {}

    def register(self, spec: ExtraResourceSpec) -> None:
        """Register an installed extra view, rejecting duplicate ids or commands."""
        if spec.view_id in self._extras:
            raise ValueError(f"Duplicate extra view_id: {spec.view_id}")
        view_cmds = self._validated_view_commands(spec)
        action_cmds = self._validated_action_commands(spec, set(view_cmds))
        self._extras[spec.view_id] = spec
        for cmd in view_cmds:
            self._commands[cmd] = spec
        for cmd, action in action_cmds.items():
            self._actions[cmd] = (spec, action)

    def _validated_view_commands(self, spec: ExtraResourceSpec) -> list[str]:
        names = [spec.command, *spec.aliases]
        seen: set[str] = set()
        normalized: list[str] = []
        for raw in names:
            cmd = raw.strip().lower()
            if not cmd:
                raise ValueError(f"Empty command name for extra {spec.view_id}")
            if cmd in seen or cmd in self._commands or cmd in self._actions:
                raise ValueError(f"Conflicting command name: {cmd}")
            seen.add(cmd)
            normalized.append(cmd)
        return normalized

    def _validated_action_commands(
        self, spec: ExtraResourceSpec, reserved: set[str]
    ) -> dict[str, ResourceAction]:
        mapped: dict[str, ResourceAction] = {}
        for action in spec.actions:
            if action.command is None:
                continue
            cmd = action.command.strip().lower()
            if not cmd:
                raise ValueError(f"Empty action command for extra {spec.view_id}")
            if cmd in reserved or cmd in mapped or cmd in self._commands or cmd in self._actions:
                raise ValueError(f"Conflicting action command: {cmd}")
            mapped[cmd] = action
        return mapped

    def register_dynamic(self, spec: ExtraResourceSpec) -> None:
        """Upsert an ephemeral generic CRD view without polluting ``all_extras()``."""
        self._dynamic[spec.view_id] = spec

    def get_view(self, view_id: str) -> ExtraResourceSpec | None:
        """Look up a registered extra or dynamic CRD view by ``view_id``."""
        spec = self._extras.get(view_id)
        return spec if spec is not None else self._dynamic.get(view_id)

    def find_by_api(self, api_prefix: str, plural: str) -> ExtraResourceSpec | None:
        """Find a view matching ``(api_prefix, plural)``, preferring registered extras."""
        for spec in self._extras.values():
            if spec.api_spec.api_prefix == api_prefix and spec.api_spec.plural == plural:
                return spec
        for spec in self._dynamic.values():
            if spec.api_spec.api_prefix == api_prefix and spec.api_spec.plural == plural:
                return spec
        return None

    def all_extras(self) -> tuple[ExtraResourceSpec, ...]:
        """Return only explicitly registered extras (excluding dynamic CRD views)."""
        return tuple(self._extras.values())

    def action_for_command(self, name: str) -> tuple[ExtraResourceSpec, ResourceAction] | None:
        """Resolve a command token to its owning extra spec and action."""
        return self._actions.get(name.lower())

    def snapshot(self) -> _RegistrySnapshot:
        """Return shallow copies of registered extras, commands, and actions."""
        return _RegistrySnapshot(dict(self._extras), dict(self._commands), dict(self._actions))

    def restore(self, snap: _RegistrySnapshot) -> None:
        """Restore registered extras, commands, and actions from a snapshot."""
        self._extras = dict(snap.extras)
        self._commands = dict(snap.commands)
        self._actions = dict(snap.actions)

    def clear(self) -> None:
        """Remove all registered extras and dynamic views."""
        self._extras.clear()
        self._dynamic.clear()
        self._commands.clear()
        self._actions.clear()


@dataclass(slots=True)
class _DiscoveryState:
    loaded: bool = False
    disabled: bool = False


_REGISTRY = ExtraRegistry()
_STATE = _DiscoveryState()


def get_registry() -> ExtraRegistry:
    """Return the process-wide extra registry."""
    return _REGISTRY


def load_extras(*, force: bool = False) -> None:
    """Discover and invoke ``kuno.extras`` entry points, isolating failures."""
    if not force and (_STATE.loaded or _STATE.disabled):
        return
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        snap = _REGISTRY.snapshot()
        try:
            register = ep.load()
            if callable(register):
                register(_REGISTRY)
        except Exception as error:  # noqa: BLE001
            _REGISTRY.restore(snap)
            logger.warning("Failed to load extra %r: %s", ep.name, error)
    _STATE.loaded = True


def reset_registry(*, disable_discovery: bool = False) -> None:
    """Clear the global registry and reset entry-point discovery state."""
    _REGISTRY.clear()
    _STATE.loaded = False
    _STATE.disabled = disable_discovery


def _column_key(title: str, used: set[str]) -> str:
    base = _SLUG_RE.sub("_", title.strip().lower()).strip("_") or "col"
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _printer_columns(version: Mapping[str, object]) -> list[tuple[ExtraColumn, str, str]]:
    result: list[tuple[ExtraColumn, str, str]] = []
    used: set[str] = {"age"}
    for entry in as_seq(version.get("additionalPrinterColumns")):
        col = as_map(entry)
        priority = col.get("priority", 0)
        if priority not in (None, 0):
            continue
        title = text(col.get("name"), "")
        json_path = text(col.get("jsonPath"), "")
        if not title or not json_path or title.lower() == "age":
            continue
        col_type = text(col.get("type"), "string").lower()
        key = _column_key(title, used)
        sortable = col_type in {"integer", "number", "date"}
        result.append((ExtraColumn(title, key, sortable=sortable), json_path, col_type))
        if len(result) >= _MAX_PRINTER_COLUMNS:
            break
    return result


def _sort_value(value: object, col_type: str, now: datetime) -> int | str:
    if col_type == "date":
        parsed = parse_iso_age_seconds(value, now)
        return 0 if parsed is None else parsed
    if col_type in {"integer", "number"}:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return int(value)
        return 0
    return "" if value is None else str(value)


def build_generic_crd_spec(raw_crd: Mapping[str, object]) -> ExtraResourceSpec | None:
    """Build an ephemeral :class:`ExtraResourceSpec` from a raw CRD object."""
    spec = as_map(raw_crd.get("spec"))
    names = as_map(spec.get("names"))
    group = text(spec.get("group"), "")
    crd_kind = text(names.get("kind"), "")
    plural = text(names.get("plural"), "")
    scope = text(spec.get("scope"), "Namespaced")
    chosen = preferred_crd_version(as_seq(spec.get("versions")))
    if not group or not crd_kind or not plural or chosen is None:
        return None
    version = text(chosen.get("name"), "")
    if not version:
        return None

    printer_cols = _printer_columns(chosen)
    columns = (*(col for col, _, _ in printer_cols), ExtraColumn("Age", "age", sortable=True))
    namespaced = scope != "Cluster"
    capabilities = DEFAULT_EXTRA_CAPS if namespaced else DEFAULT_EXTRA_CAPS - {"events"}
    singular = text(names.get("singular"), crd_kind.lower())
    api_prefix = f"/apis/{group}/{version}"

    def _parse(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
        name = text(nested(raw, "metadata", "name"), "")
        if not name:
            return None
        namespace = text(nested(raw, "metadata", "namespace"), "")
        cells: dict[str, str | tuple[str, str]] = {}
        sort_values: dict[str, int | str] = {}
        details: list[tuple[str, str]] = [
            ("group", group),
            ("version", version),
            ("scope", scope),
        ]
        if namespace:
            details.append(("namespace", namespace))
        for col, json_path, col_type in printer_cols:
            value = eval_jsonpath(raw, json_path)
            rendered = format_printer_value(value, col_type, now)
            cells[col.key] = rendered
            details.append((col.title.lower(), rendered))
            if col.sortable:
                sort_values[col.key] = _sort_value(value, col_type, now)
        age = age_seconds(raw, now)
        age_text = format_age(age)
        cells["age"] = age_text
        sort_values["age"] = 0 if age is None else age
        details.append(("age", age_text))
        return CustomRow(
            name=name,
            kind=singular,
            namespace=namespace,
            cells=cells,
            sort_values=sort_values,
            details=tuple(details),
            raw=dict(raw),
        )

    return ExtraResourceSpec(
        view_id=f"crd:{group}/{plural}",
        title=crd_kind,
        singular=singular,
        api_spec=ResourceApiSpec(
            api_prefix=api_prefix,
            plural=plural,
            k8s_kind=crd_kind,
            namespaced=namespaced,
        ),
        columns=columns,
        parse_row=_parse,
        command=plural,
        description=f"List {crd_kind} resources",
        capabilities=capabilities,
        group_name=group,
    )
