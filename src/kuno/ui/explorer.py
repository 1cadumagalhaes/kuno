"""The explorer screen: view table, info panel, live watch and command bar."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import partial
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from typing import TYPE_CHECKING, ClassVar, Literal, TypeAlias, assert_never, cast

from rich.text import Text
from textual import events, on, work
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Footer, Input, Static
from typing_extensions import override

from kuno import commands, models
from kuno.config import DEFAULT_THEME, effective_hidden_namespaces, save_config
from kuno.ext import (
    ActionContext,
    ExtraResourceSpec,
    ResourceAction,
    build_generic_crd_spec,
    get_registry,
)
from kuno.k8s.client import KubeApiError
from kuno.k8s.kubeconfig import UnknownContextError
from kuno.k8s.kubectl import (
    KubectlNotFoundError,
    PortForwardError,
    build_exec_command,
    extract_target_ports,
    find_kubectl,
    run_exec_session,
)
from kuno.k8s.overview import fetch_overview
from kuno.k8s.resources import (
    DeletePodsResult,
    ListResult,
    container_rows,
    delete_pods,
    delete_resource,
    dump_resource_yaml,
    events_path,
    get_pod_workload,
    get_resource_events,
    get_resource_events_with_version,
    list_events_with_version,
    list_namespaces,
    list_pods_for_workload,
    list_resources,
    maybe_resource_spec,
    parse_event_summary,
    parse_row,
    read_resource_raw,
    render_describe_text,
    render_row_details,
    resource_path,
    resource_spec,
    restart_resource,
    set_cronjob_suspended,
    trigger_cronjob,
)
from kuno.ui.chrome import KunoScreen
from kuno.ui.logs_screen import LogsScreen
from kuno.ui.modals import (
    AboutScreen,
    ConfigScreen,
    ConfirmActionScreen,
    ContainerPickerScreen,
    PortForwardScreen,
    ShortcutScreen,
)
from kuno.ui.overview_screen import OverviewScreen
from kuno.ui.registry import (
    ALL_NS_NAME_WIDTH,
    Capability,
    ViewSpec,
    row_namespace,
    view_spec,
)
from kuno.ui.table import CellSpec, TableSync
from kuno.ui.viewer import (
    ConfigMapDataScreen,
    DescribeScreen,
    EventsScreen,
    ManifestScreen,
    SecretDecodeScreen,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from textual.app import ComposeResult
    from textual.binding import BindingType
    from textual.notifications import SeverityLevel
    from textual.timer import Timer

    from kuno.k8s.client import KubeClient, WatchEvent

MAX_SUGGESTIONS = 4
POLL_SECONDS = 3.0
QUIET_STATUSES = frozenset({0, 401, 403, 404})
NAMESPACE_TTL_SECONDS = 30.0
FLUSH_SECONDS = 0.12
ViewerAction: TypeAlias = Literal["logs", "yaml", "describe", "events", "overview"]
WorkloadKind: TypeAlias = Literal["deployment", "statefulset", "daemonset", "job"]

_AREA_ACTIONS: Mapping[str, Capability] = {
    "delete_selected": "delete",
    "restart_selected": "restart",
    "open_logs": "logs",
    "open_deployment_logs": "logs",
    "describe_selected": "describe",
    "yaml_selected": "yaml",
    "toggle_hidden_namespaces": "toggle_hidden",
    "trigger_cronjob": "trigger",
    "toggle_suspend_cronjob": "suspend",
    "open_port_forward": "portforward",
    "toggle_favorite": "toggle_favorite",
}


@dataclass(frozen=True, slots=True)
class DeleteConfirm:
    view: models.ViewId
    name: str
    namespace: str


@dataclass(frozen=True, slots=True)
class _CachedView:
    items: list[models.ResourceRow]
    raw_by_key: dict[str, dict[str, object]]


@dataclass(frozen=True, slots=True)
class RestartConfirm:
    view: models.ExplorerView
    name: str
    namespace: str


@dataclass(frozen=True, slots=True)
class ClearPodsConfirm:
    status: models.ClearPodStatus
    names: tuple[str, ...]
    namespace: str
    by_namespace: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True, slots=True)
class TriggerCronJobConfirm:
    name: str
    namespace: str


@dataclass(frozen=True, slots=True)
class SuspendCronJobConfirm:
    name: str
    namespace: str
    suspend: bool


@dataclass(frozen=True, slots=True)
class _ViewScope:
    label: str
    namespace: str | None = None
    all_namespaces: bool = False
    label_selector: str | None = None
    field_selector: str | None = None
    node_name: str | None = None
    owner_kind: str | None = None
    owner_name: str | None = None


ConfirmAction: TypeAlias = (
    DeleteConfirm
    | RestartConfirm
    | ClearPodsConfirm
    | TriggerCronJobConfirm
    | SuspendCronJobConfirm
)


def _cell_plain(spec: CellSpec) -> str:
    return spec[0] if isinstance(spec, tuple) else spec


def _matches_label_selector(raw: Mapping[str, object] | None, selector: str) -> bool:
    metadata = raw.get("metadata") if isinstance(raw, Mapping) else None
    labels_obj = metadata.get("labels") if isinstance(metadata, Mapping) else None
    labels = labels_obj if isinstance(labels_obj, Mapping) else {}
    for raw_part in selector.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if "!=" in part:
            key, value = part.split("!=", 1)
            if labels.get(key) == value:
                return False
        elif "=" in part:
            key, value = part.split("=", 1)
            if labels.get(key) != value:
                return False
        elif part not in labels:
            return False
    return True


def _raw_spec(raw: Mapping[str, object] | None) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        return {}
    spec = raw.get("spec")
    return cast("Mapping[str, object]", spec) if isinstance(spec, Mapping) else {}


def _selector_text(value: object) -> str:
    if not isinstance(value, Mapping):
        return ""
    return ",".join(f"{key}={item}" for key, item in sorted(value.items()) if isinstance(item, str))


def _matches_scope(
    row: models.ResourceRow,
    raw: Mapping[str, object] | None,
    scope: _ViewScope,
) -> bool:
    if scope.label_selector is not None and not _matches_label_selector(raw, scope.label_selector):
        return False
    if scope.node_name is not None and not (
        isinstance(row, models.PodRow) and row.node == scope.node_name
    ):
        return False
    if scope.owner_kind is not None and scope.owner_name is not None:
        metadata = raw.get("metadata") if isinstance(raw, Mapping) else None
        refs = metadata.get("ownerReferences") if isinstance(metadata, Mapping) else None
        if not isinstance(refs, list) or not any(
            isinstance(entry, Mapping)
            and entry.get("kind") == scope.owner_kind
            and entry.get("name") == scope.owner_name
            for entry in refs
        ):
            return False
    return True


def matches_table_filter(
    row: models.ResourceRow,
    raw: Mapping[str, object] | None,
    query: str,
    *,
    cells_text: Sequence[str] = (),
    include_namespace: bool = False,
) -> bool:
    """Return whether ``row`` matches a table filter query (text, ``!exclude``, ``-l``)."""
    tokens = query.split()
    if not tokens:
        return True
    parts = [row.name, *([row_namespace(row)] if include_namespace else []), *cells_text]
    haystack = " ".join(part for part in parts if part).lower()
    index = 0
    while index < len(tokens):
        part = tokens[index]
        if part == "-l":
            if index + 1 < len(tokens):
                if not _matches_label_selector(raw, tokens[index + 1]):
                    return False
                index += 2
                continue
            index += 1
            continue
        if part.startswith("-l"):
            selector = part[2:]
            if selector and not _matches_label_selector(raw, selector):
                return False
        elif part.startswith("!"):
            term = part[1:].lower()
            if term and term in haystack:
                return False
        elif part.lower() not in haystack:
            return False
        index += 1
    return True


class ExplorerTable(DataTable[str | Text]):
    def __init__(self, *, id: str) -> None:  # noqa: A002
        super().__init__(id=id)
        self.cursor_type = "row"
        self.zebra_stripes = True


class ExplorerScreen(KunoScreen[None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("backspace", "go_back", "Back", key_display="Bksp"),
        Binding("escape", "handle_escape", show=False),
        Binding("colon", "open_command_bar", "Command"),
        Binding("slash", "open_filter_bar", "Filter"),
        Binding("question_mark", "show_shortcuts", "Shortcuts"),
        Binding("d", "describe_selected", show=False),
        Binding("y", "yaml_selected", show=False),
        Binding("x", "decode_selected", show=False),
        Binding("l", "open_logs", show=False),
        Binding("L", "open_logs", "Logs"),
        Binding("ctrl+l", "open_deployment_logs", show=False),
        Binding("ctrl+d", "delete_selected", show=False),
        Binding("ctrl+r", "restart_selected", show=False),
        Binding("t", "trigger_cronjob", "Trigger", show=False),
        Binding("s", "context_s", "Shell/Suspend", show=False),
        Binding("F", "open_port_forward", "Port-Forward", show=False),
        Binding("ctrl+e", "events_selected", show=False),
        Binding("ctrl+x", "clear_failed", show=False),
        Binding("i", "toggle_info", "Info"),
        Binding("r", "refresh_pods", "Refresh"),
        Binding("ctrl+o", "cycle_sort", show=False),
        Binding("0", "toggle_all_namespaces", "All NS", show=False),
        Binding("j", "move_row(1)", show=False),
        Binding("k", "move_row(-1)", show=False),
        Binding("g", "jump_edge('top')", show=False),
        Binding("G", "jump_edge('bottom')", show=False),
        Binding("C", "open_view('contexts')", "Contexts"),
        Binding("N", "open_view('namespaces')", "Namespaces"),
        Binding("P", "open_view('pods')", show=False),
        Binding("h", "toggle_hidden_namespaces", "Hidden", show=False),
        Binding("f", "toggle_favorite", "Favorite", show=False),
        Binding("tab", "command_tab", show=False, priority=True),
        Binding("shift+tab", "focus_previous", show=False),
    ]

    _table: ExplorerTable
    _info: Static
    _panel: Vertical
    _info_panel: VerticalScroll
    _filter_area: Vertical
    _filter_input: Input
    _command_area: Vertical
    _input: Input
    _suggestions: Static

    def __init__(self) -> None:
        super().__init__()
        self.current_view: models.ViewId = models.ExplorerView.PODS
        self.show_hidden_namespaces = False
        self.all_namespaces = False
        self.info_visible = False
        self.container_pod_name: str | None = None
        self.container_pod_namespace: str | None = None
        self.filter_bar_visible = False
        self.filter_query = ""
        self.command_bar_visible = False
        self.command_suggestions: list[str] = []
        self.command_suggestion_index = 0
        self._suggestion_picked = False
        self._rows: list[models.ResourceRow] = []
        self._rows_by_key: dict[str, models.ResourceRow] = {}
        self._raw_by_key: dict[str, dict[str, object]] = {}
        self._view_cache: dict[tuple[str, str, models.ViewId, str | None], _CachedView] = {}
        self._scope: _ViewScope | None = None
        self._visible_keys: list[str] = []
        self._table_sync: TableSync[models.ResourceRow] | None = None
        self._history: list[tuple[models.ViewId, str | None, str | None, _ViewScope | None]] = []
        self._pending: set[str] = set()
        self._pending_focus_name: str | None = None
        self._sort_column: str | None = None
        self._sort_reverse = False
        self._detail_key: str | None = None
        self._detail_raw: Mapping[str, object] | None = None
        self._flush_timer: Timer | None = None
        self._poll_timer: Timer | None = None
        self._namespaces_loaded_at = 0.0

    @override
    def compose(self) -> ComposeResult:
        yield from self.compose_header()
        with Horizontal(id="explorer"):
            with Vertical(id="pod-panel"):
                yield ExplorerTable(id="pod-table")
            with VerticalScroll(id="info-panel", can_focus=False):
                yield Static("", id="pod-info")
        with Vertical(id="filter-area"), Horizontal(id="filter-bar"):
            yield Static("/", id="filter-prefix")
            yield Input(placeholder="filter (text, !exclude, -l key=val)", id="filter-input")
        with Vertical(id="command-area"):
            with Horizontal(id="command-bar"):
                yield Static(":", id="command-prefix")
                yield Input(placeholder="command", id="command-input")
            yield Static("", id="command-suggestions")
        yield Footer()

    def on_mount(self) -> None:
        startup = self.kuno_app.resolved_startup_config or self.kuno_app.startup_config
        self.all_namespaces = startup.all_namespaces
        self._table = self.query_one("#pod-table", ExplorerTable)
        self._info = self.query_one("#pod-info", Static)
        self._panel = self.query_one("#pod-panel", Vertical)
        self._info_panel = self.query_one("#info-panel", VerticalScroll)
        self._filter_area = self.query_one("#filter-area", Vertical)
        self._filter_input = self.query_one("#filter-input", Input)
        self._command_area = self.query_one("#command-area", Vertical)
        self._input = self.query_one("#command-input", Input)
        self._suggestions = self.query_one("#command-suggestions", Static)
        self._filter_area.display = False
        self._command_area.display = False
        self._info_panel.display = self.info_visible
        self._table.focus()
        self.kuno_app.port_forwards.set_on_change(self._on_port_forwards_change)
        self._apply_initial_view(startup.initial_view)
        self._update_chrome()
        self.refresh_current_view()

    def _apply_initial_view(self, initial_view: str | None) -> None:
        """Open the view asked for at startup; an unusable one warns and stays on pods."""
        if initial_view is None or not initial_view.strip():
            return
        try:
            command = commands.parse_command(
                initial_view, aliases=self.kuno_app.kuno_config.aliases
            )
        except ValueError:
            self.notify(f"Unknown view: {initial_view}", severity="warning")
            return
        match command:
            case commands.SwitchViewCmd(view=view):
                self.current_view = view
            case commands.SimpleCmd(action="overview"):
                self.call_after_refresh(self.action_open_overview)
            case _:
                self.notify(f"Unknown view: {initial_view}", severity="warning")

    def on_unmount(self) -> None:
        self._stop_polling()
        self.kuno_app.port_forwards.set_on_change(None)

    def _on_port_forwards_change(self) -> None:
        if not self.is_mounted:
            return
        self._update_chrome()
        if self.current_view is models.ExplorerView.PORTFORWARDS:
            self.refresh_current_view()

    @override
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "context_s":
            caps = self._active_view_spec().capabilities
            return "shell" in caps or "suspend" in caps
        capability = _AREA_ACTIONS.get(action)
        if capability is not None:
            return capability in self._active_view_spec().capabilities
        return bool(self._history) if action == "go_back" else True

    def _active_view_spec(self) -> ViewSpec:
        return view_spec(self.current_view, all_namespaces=self._effective_all_namespaces())

    def _effective_all_namespaces(self) -> bool:
        return self.all_namespaces or (self._scope is not None and self._scope.all_namespaces)

    def _is_namespaced_view(self, view: models.ViewId) -> bool:
        api_spec = maybe_resource_spec(view)
        if api_spec is not None:
            return api_spec.namespaced
        return view not in (models.ExplorerView.CONTEXTS, models.ExplorerView.PORTFORWARDS)

    def _effective_namespace(self, view: models.ViewId) -> str | None:
        target = self._target()
        if target is None:
            return None
        if self._effective_all_namespaces() and self._is_namespaced_view(view):
            return None
        return target[1]

    def _row_namespace(self, row: models.ResourceRow, fallback: str) -> str:
        return row_namespace(row) or fallback

    def _require_writable(self, action_label: str) -> bool:
        if self.kuno_app.is_read_only():
            self.notify(f"Read-only mode: {action_label} is disabled", severity="warning")
            return False
        return True

    def _target(self) -> tuple[str, str] | None:
        resolved = self.kuno_app.resolved_startup_config
        if resolved is None or resolved.context is None or resolved.namespace is None:
            return None
        return resolved.context, resolved.namespace

    def _hidden_patterns(self) -> tuple[str, ...]:
        target = self._target()
        return effective_hidden_namespaces(
            self.kuno_app.kuno_config, None if target is None else target[0]
        )

    def _allow(self, capability: Capability) -> bool:
        spec = self._active_view_spec()
        if capability in spec.capabilities:
            return True
        self.notify(f"Not available in {spec.title.lower()}", severity="warning")
        return False

    def _notify_load_error(self, error: KubeApiError | UnknownContextError) -> None:
        view = self.current_view
        if (
            isinstance(error, KubeApiError)
            and error.status == 404
            and isinstance(view, str)
            and (api_spec := maybe_resource_spec(view)) is not None
        ):
            title = view_spec(view).title
            resource = f"{api_spec.api_prefix}/{api_spec.plural}"
            self.notify(
                f"{title}: CRD not installed in this cluster ({resource})",
                severity="error",
            )
            return
        label = (
            view.value if isinstance(view, models.ExplorerView) else view_spec(view).title.lower()
        )
        self.notify(f"{label}: {error}", severity="error")

    @work(exclusive=True, group="refresh")
    async def refresh_current_view(self) -> None:
        try:
            await self._reload()
        except (KubeApiError, UnknownContextError) as error:
            self._pending_focus_name = None
            self._notify_load_error(error)
        finally:
            self.kuno_app.dismiss_splash()

    def _reload_port_forwards(self) -> None:
        self._stop_polling()
        self._adopt(list(self.kuno_app.port_forwards.rows()), {})
        self._sync_table()
        if self._pending_focus_name is not None:
            self._focus_pending(self._pending_focus_name)
            self._pending_focus_name = None
        self._update_chrome()
        self._update_info()

    async def _reload(self) -> None:
        view = self.current_view
        if view == models.ExplorerView.PORTFORWARDS:
            self._reload_port_forwards()
            return
        target = self._target()
        if target is None:
            self._info.update(f"{view_spec(view).singular}\n(startup not resolved)")
            return
        context, namespace = target
        scope = self._scope
        label_selector = None if scope is None else scope.label_selector
        field_selector = None if scope is None else scope.field_selector
        if scope is not None:
            list_ns = (
                None
                if scope.all_namespaces
                else (scope.namespace or self._effective_namespace(view))
            )
        else:
            list_ns = (
                self.container_pod_namespace
                if view == models.ExplorerView.CONTAINERS
                and self.container_pod_name is not None
                and self.container_pod_namespace is not None
                else self._effective_namespace(view)
            )
        result = await list_resources(
            self.kuno_app.client(context),
            view,
            list_ns,
            current_namespace=namespace,
            hidden_patterns=self._hidden_patterns(),
            show_hidden=self.show_hidden_namespaces,
            container_pod_name=self.container_pod_name,
            label_selector=label_selector,
            field_selector=field_selector,
            config_file=self.kuno_app.startup_config.kubeconfig,
            favorite_contexts=self.kuno_app.kuno_config.favorite_contexts,
            favorite_namespaces=self.kuno_app.kuno_config.favorite_namespaces,
        )
        if view != self.current_view:
            return
        items, raw_by_key = self._apply_scope(result)
        self._adopt(items, raw_by_key)
        if (cache_key := self._cache_key(view, self.container_pod_name)) is not None:
            self._view_cache[cache_key] = _CachedView(list(result.items), dict(result.raw_by_key))
        self._sync_table()
        if self._pending_focus_name is not None:
            self._focus_pending(self._pending_focus_name)
            self._pending_focus_name = None
        self._update_chrome()
        self._update_info()
        self._load_namespaces(context, namespace)
        self._start_watch(list_ns, result.resource_version, self._scope_watch_params())

    def _apply_scope(
        self, result: ListResult[models.ResourceRow]
    ) -> tuple[list[models.ResourceRow], dict[str, dict[str, object]]]:
        scope = self._scope
        if scope is None:
            return result.items, result.raw_by_key
        key_fn = self._active_view_spec().key_fn
        scoped_items: list[models.ResourceRow] = []
        scoped_raw: dict[str, dict[str, object]] = {}
        for item in result.items:
            item_key = key_fn(item)
            item_ns = row_namespace(item)
            candidates = (
                (item_key, f"{item_ns}/{item.name}", item.name)
                if item_ns
                else (item_key, item.name)
            )
            raw = next(
                (result.raw_by_key[key] for key in candidates if key in result.raw_by_key),
                {},
            )
            if _matches_scope(item, raw, scope):
                scoped_items.append(item)
                scoped_raw[item_key] = raw
        return scoped_items, scoped_raw

    def _scope_watch_params(self) -> dict[str, str] | None:
        scope = self._scope
        if scope is None:
            return None
        collected: dict[str, str] = {}
        if scope.label_selector is not None:
            collected["labelSelector"] = scope.label_selector
        if scope.field_selector is not None:
            collected["fieldSelector"] = scope.field_selector
        return collected or None

    def _adopt(
        self,
        items: list[models.ResourceRow],
        raw_by_key: Mapping[str, dict[str, object]] | None = None,
    ) -> None:
        key_fn = self._active_view_spec().key_fn
        self._rows = list(items)
        self._rows_by_key = {key_fn(row): row for row in items}
        self._raw_by_key = {} if raw_by_key is None else dict(raw_by_key)

    def _cache_key(
        self, view: models.ViewId, pod_name: str | None
    ) -> tuple[str, str, models.ViewId, str | None] | None:
        if self._scope is not None:
            return None
        target = self._target()
        if target is None:
            return None
        scope_ns = (
            ("*" if self.all_namespaces else target[1]) if self._is_namespaced_view(view) else ""
        )
        return (target[0], scope_ns, view, pod_name)

    def _raw_for(
        self, view: models.ViewId, name: str, namespace: str | None = None
    ) -> Mapping[str, object] | None:
        keys = (
            (f"{namespace}/{name}", name)
            if self._effective_all_namespaces() and namespace is not None and namespace != ""
            else (name,)
        )
        same_bucket = view == self.current_view or (
            view == models.ExplorerView.PODS and self.current_view == models.ExplorerView.CONTAINERS
        )
        if same_bucket:
            for key in keys:
                if (raw := self._raw_by_key.get(key)) is not None:
                    return raw
        if (cache_key := self._cache_key(view, None)) is not None and (
            cached := self._view_cache.get(cache_key)
        ) is not None:
            for key in keys:
                if (raw := cached.raw_by_key.get(key)) is not None:
                    return raw
        return None

    def _load_namespaces(self, context: str, namespace: str) -> None:
        if time.monotonic() - self._namespaces_loaded_at >= NAMESPACE_TTL_SECONDS:
            self._namespaces_loaded_at = time.monotonic()
            self._fetch_namespaces(context, namespace)

    @work(group="namespaces", exclusive=True)
    async def _fetch_namespaces(self, context: str, namespace: str) -> None:
        try:
            names = await list_namespaces(
                self.kuno_app.client(context),
                hidden_patterns=self._hidden_patterns(),
                protected=[namespace],
            )
        except KubeApiError:
            return
        self.kuno_app.available_namespaces = names

    def _start_watch(
        self,
        namespace: str | None,
        resource_version: str,
        params: Mapping[str, str] | None = None,
    ) -> None:
        spec = maybe_resource_spec(self.current_view)
        if spec is None or not spec.watchable or resource_version == "":
            return
        self._stop_polling()
        self._watch_view(self.current_view, namespace, resource_version, params)

    @work(exclusive=True, group="watch")
    async def _watch_view(
        self,
        view: models.ViewId,
        namespace: str | None,
        resource_version: str,
        params: Mapping[str, str] | None = None,
    ) -> None:
        spec = maybe_resource_spec(view)
        target = self._target()
        if spec is None or target is None:
            return
        started = time.monotonic()
        try:
            watch_params = None if params is None else dict(params)
            async for event in self.kuno_app.client(target[0]).watch(
                resource_path(spec, namespace),
                resource_version=resource_version,
                params=watch_params,
            ):
                if view != self.current_view:
                    return
                if event.event_type == "ERROR":
                    self.refresh_current_view()
                    return
                self._apply_watch(event)
        except KubeApiError as error:
            if error.status == 410:
                self.refresh_current_view()
                return
            if error.status not in QUIET_STATUSES:
                self.notify(f"Watch stopped ({error.status}); polling", severity="warning")
            self._fallback_polling()
            return
        if time.monotonic() - started < POLL_SECONDS:
            self._fallback_polling()
            return
        self.refresh_current_view()

    def _fallback_polling(self) -> None:
        self._poll_timer = self._poll_timer or self.set_interval(
            POLL_SECONDS, self.refresh_current_view
        )

    def _stop_polling(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.stop()
            self._poll_timer = None

    def _apply_watch(self, event: WatchEvent) -> None:
        name = _object_name(event.obj)
        if name is None:
            return
        ns = _object_namespace(event.obj)
        key = (
            f"{ns}/{name}"
            if self._effective_all_namespaces()
            and self._is_namespaced_view(self.current_view)
            and ns
            else name
        )
        row = self._watch_row(event.obj)
        if event.event_type == "DELETED":
            self._rows_by_key.pop(key, None)
            self._raw_by_key.pop(key, None)
        elif (
            row is not None
            and not self._filtered(row)
            and (self._scope is None or _matches_scope(row, event.obj, self._scope))
        ):
            if (
                isinstance(row, models.PodRow)
                and row.cpu_use_m is None
                and row.mem_use_b is None
                and isinstance(prev := self._rows_by_key.get(key), models.PodRow)
            ):
                row = replace(row, cpu_use_m=prev.cpu_use_m, mem_use_b=prev.mem_use_b)
            self._rows_by_key[key] = row
            self._raw_by_key[key] = dict(event.obj)
        else:
            if self._scope is not None and event.event_type in ("ADDED", "MODIFIED"):
                self._rows_by_key.pop(key, None)
                self._raw_by_key.pop(key, None)
            return
        self._schedule_flush()

    def _watch_row(self, obj: Mapping[str, object]) -> models.ResourceRow | None:
        target = self._target()
        try:
            return parse_row(
                self.current_view,
                obj,
                current_namespace=None if target is None else target[1],
                hidden_patterns=self._hidden_patterns(),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def _filtered(self, row: models.ResourceRow | None) -> bool:
        return (
            isinstance(row, models.NamespaceRow)
            and row.hidden
            and not row.current
            and not self.show_hidden_namespaces
        )

    def _schedule_flush(self) -> None:
        self._flush_timer = self._flush_timer or self.set_timer(FLUSH_SECONDS, self._flush_rows)

    def _flush_rows(self) -> None:
        self._flush_timer = None
        self._rows = list(self._rows_by_key.values())
        if (cache_key := self._cache_key(self.current_view, self.container_pod_name)) is not None:
            self._view_cache[cache_key] = _CachedView(list(self._rows), dict(self._raw_by_key))
        self._sync_table()
        self._update_chrome()
        self._update_info()

    def _ordered_rows(self) -> list[models.ResourceRow]:
        spec = self._active_view_spec()
        rows = list(self._rows)
        if self.filter_query.strip():
            filtered: list[models.ResourceRow] = []
            for row in rows:
                row_key = spec.key_fn(row)
                raw: Mapping[str, object] | None = self._raw_by_key.get(row_key)
                if raw is None and isinstance(row, models.CustomRow) and row.raw:
                    raw = row.raw
                cells_text = (
                    _cell_plain(spec.name_cell(row)),
                    *(_cell_plain(col.extractor(row)) for col in spec.columns),
                )
                if matches_table_filter(row, raw, self.filter_query, cells_text=cells_text):
                    filtered.append(row)
            rows = filtered
        key = None if self._sort_column is None else spec.sort_keys.get(self._sort_column)
        if key is None:
            return rows
        return sorted(rows, key=key, reverse=self._sort_reverse)

    def _sync_table(self) -> None:
        if not self.is_mounted:
            return
        spec = self._active_view_spec()
        if self._table_sync is None:
            api = maybe_resource_spec(self.current_view)
            name_width = (
                ALL_NS_NAME_WIDTH
                if self._effective_all_namespaces() and api is not None and api.namespaced
                else spec.name_width
            )
            self._table_sync = TableSync(self._table)
            self._table_sync.setup_columns(name_width, spec.columns, spec.name_cell)
            self._pending.clear()
        previous = self._cursor_key()
        ordered = self._ordered_rows()
        self._visible_keys = [spec.key_fn(row) for row in ordered]
        removed = self._table_sync.sync(ordered, spec.key_fn, self._pending)
        if removed is not None:
            self._pending.discard(removed)
            self._visible_keys = [key for key in self._visible_keys if key != removed]
        self._focus_key(previous)

    def _cursor_key(self) -> str | None:
        index = self._table.cursor_row
        return self._visible_keys[index] if 0 <= index < len(self._visible_keys) else None

    def _focus_key(self, key: str | None) -> None:
        if key is not None and key in self._visible_keys:
            self._table.move_cursor(row=self._visible_keys.index(key), animate=False)

    def _focus_pending(self, name: str) -> None:
        if name in self._visible_keys:
            self._focus_key(name)
            return
        if self.all_namespaces:
            suffix = f"/{name}"
            for key in self._visible_keys:
                if key.endswith(suffix):
                    self._focus_key(key)
                    return

    def _highlighted_row(self) -> models.ResourceRow | None:
        key = self._cursor_key()
        return None if key is None else self._rows_by_key.get(key)

    def _update_chrome(self) -> None:
        if not self.is_mounted:
            return
        spec = self._active_view_spec()
        title = spec.title
        if self.container_pod_name is not None:
            title = f"{title} ({self.container_pod_name})"
        if self._scope is not None:
            title = f"{title} ({self._scope.label})"
        if self._sort_column is not None:
            direction = "desc" if self._sort_reverse else "asc"
            title = f"{title} | sort: {self._sort_column} {direction}"
        query = self.filter_query.strip()
        if query:
            title = f"{title} | filter: {query}"
        self._panel.border_title = title
        self._info_panel.border_title = spec.info_title
        target = self._target()
        context, namespace = ("-", "-") if target is None else target
        ns_label = "all" if self._effective_all_namespaces() else namespace
        label = (
            self.current_view.value
            if isinstance(self.current_view, models.ExplorerView)
            else spec.title.lower()
        )
        if query:
            count_text = f"{len(self._ordered_rows())}/{len(self._rows)} {label}"
        else:
            count_text = f"{len(self._rows)} {label}"
        self.update_status(extra=count_text)
        self.update_breadcrumb(
            [
                (context, "breadcrumb"),
                (ns_label, "breadcrumb"),
                (spec.title, "breadcrumb-active"),
            ]
        )

    def _update_info(self) -> None:
        if not self.info_visible:
            return
        row = self._highlighted_row()
        if row is None:
            self._info.update(f"{self._active_view_spec().singular}\n(nothing selected)")
            return
        if isinstance(row, models.PodRow):
            target = self._target()
            row_ns = self._row_namespace(row, "" if target is None else target[1])
            detail_key = f"{row_ns}/{row.name}" if self.all_namespaces and row_ns else row.name
            if (cached := self._raw_for(models.ExplorerView.PODS, row.name, row_ns)) is not None:
                self._detail_key = detail_key
                self._detail_raw = cached
                self._info.update(render_row_details(row, cached))
                return
            if self._detail_key == detail_key and self._detail_raw is not None:
                self._info.update(render_row_details(row, self._detail_raw))
                return
            self._info.update(render_row_details(row))
            if self._detail_key != detail_key:
                self._detail_key = detail_key
                self._detail_raw = None
                self._load_pod_detail(row)
            return
        self._info.update(render_row_details(row))

    @work(exclusive=True, group="detail")
    async def _load_pod_detail(self, row: models.PodRow) -> None:
        target = self._target()
        if target is None:
            return
        row_ns = self._row_namespace(row, target[1])
        try:
            raw = await read_resource_raw(
                self.kuno_app.client(target[0]), models.ExplorerView.PODS, row_ns, row.name
            )
        except KubeApiError:
            return
        if self.info_visible and self._highlighted_row() == row:
            self._detail_raw = raw
            self._info.update(render_row_details(row, raw))

    @on(DataTable.RowHighlighted, "#pod-table")
    def _row_highlighted(self, _event: DataTable.RowHighlighted) -> None:
        self._update_info()

    @on(DataTable.RowSelected, "#pod-table")
    def _row_selected(self, _event: DataTable.RowSelected) -> None:
        row = self._highlighted_row()
        if row is None:
            return
        match row:
            case models.PodRow() as pod:
                self._open_pod(pod)
            case models.ContainerRow() as container:
                self._open_container_logs(container)
            case models.ContextRow(name=name):
                self._switch_context(name)
            case models.NamespaceRow(name=name):
                self._switch_namespace(name)
            case models.CrdRow() as crd:
                self._open_crd(crd)
            case models.CustomRow() as custom:
                self._open_custom(custom)
            case _:
                self._open_related_row(row)

    def _open_related_row(self, row: models.ResourceRow) -> None:
        match row:
            case (
                models.DeploymentRow()
                | models.StatefulSetRow()
                | models.DaemonSetRow()
                | models.ReplicaSetRow()
                | models.JobRow()
            ) as workload:
                self._open_related_pods(workload)
            case models.ServiceRow() as service:
                self._open_service_pods(service)
            case models.NodeRow() as node:
                self._navigate(
                    models.ExplorerView.PODS,
                    scope=_ViewScope(
                        label=f"node/{node.name}",
                        all_namespaces=True,
                        field_selector=f"spec.nodeName={node.name}",
                        node_name=node.name,
                    ),
                )
            case models.CronJobRow() as cronjob:
                target = self._target()
                row_ns = self._row_namespace(cronjob, "" if target is None else target[1])
                self._navigate(
                    models.ExplorerView.JOBS,
                    scope=_ViewScope(
                        label=f"cronjob/{cronjob.name}",
                        namespace=row_ns,
                        owner_kind="CronJob",
                        owner_name=cronjob.name,
                    ),
                )
            case models.IngressRow() as ingress:
                self._open_ingress_service(ingress)
            case _:
                self._set_info_visible(visible=True)

    def _open_related_pods(
        self,
        row: (
            models.DeploymentRow
            | models.StatefulSetRow
            | models.DaemonSetRow
            | models.ReplicaSetRow
            | models.JobRow
        ),
    ) -> None:
        target = self._target()
        row_ns = self._row_namespace(row, "" if target is None else target[1])
        raw = self._raw_for(self.current_view, row.name, row_ns)
        selector = _raw_spec(raw).get("selector")
        match_labels = selector.get("matchLabels") if isinstance(selector, Mapping) else None
        label_selector = _selector_text(match_labels)
        if label_selector:
            self._navigate(
                models.ExplorerView.PODS,
                scope=_ViewScope(
                    label=f"{row.kind}/{row.name}",
                    namespace=row_ns,
                    label_selector=label_selector,
                ),
            )
            return
        if isinstance(row, models.JobRow):
            self._navigate(
                models.ExplorerView.PODS,
                scope=_ViewScope(
                    label=f"job/{row.name}",
                    namespace=row_ns,
                    owner_kind="Job",
                    owner_name=row.name,
                ),
            )
            return
        self.notify(f"{row.name} has no selector", severity="warning")
        self._set_info_visible(visible=True)

    def _open_service_pods(self, row: models.ServiceRow) -> None:
        target = self._target()
        row_ns = self._row_namespace(row, "" if target is None else target[1])
        raw = self._raw_for(models.ExplorerView.SERVICES, row.name, row_ns)
        label_selector = _selector_text(_raw_spec(raw).get("selector"))
        if label_selector:
            self._navigate(
                models.ExplorerView.PODS,
                scope=_ViewScope(
                    label=f"service/{row.name}",
                    namespace=row_ns,
                    label_selector=label_selector,
                ),
            )
            return
        self.notify(f"{row.name} has no selector", severity="warning")
        self._set_info_visible(visible=True)

    def _open_ingress_service(self, row: models.IngressRow) -> None:
        target = self._target()
        row_ns = self._row_namespace(row, "" if target is None else target[1])
        if row.backends:
            service = row.backends[0]
            self._pending_focus_name = (
                f"{row_ns}/{service}" if self.all_namespaces and row_ns else service
            )
            self._navigate(models.ExplorerView.SERVICES)
            return
        self.notify(f"{row.name} has no backend service", severity="warning")
        self._set_info_visible(visible=True)

    def _open_crd(self, crd: models.CrdRow) -> None:
        registry = get_registry()
        api_prefix = f"/apis/{crd.group}/{crd.version}"
        existing = registry.find_by_api(api_prefix, crd.plural)
        if existing is not None:
            self._navigate(existing.view_id)
            return
        raw = self._raw_for(models.ExplorerView.CRDS, crd.name)
        if raw is not None and (dynamic := build_generic_crd_spec(raw)) is not None:
            registry.register_dynamic(dynamic)
            self._navigate(dynamic.view_id)
            return
        self._set_info_visible(visible=True)

    def _open_custom(self, row: models.CustomRow) -> None:
        extra = (
            get_registry().get_view(self.current_view)
            if isinstance(self.current_view, str)
            else None
        )
        if extra is not None and extra.on_select is not None:
            self._run_extra_handler(extra, row, extra.on_select, refresh_after=False)
            return
        self._set_info_visible(visible=True)

    def _open_pod(self, pod: models.PodRow) -> None:
        if len(pod.containers) == 1:
            self._push_pod_logs(pod)
        else:
            target = self._target()
            pod_ns = self._row_namespace(pod, "" if target is None else target[1]) or None
            self._navigate(models.ExplorerView.CONTAINERS, pod.name, pod_namespace=pod_ns)

    def _push_pod_logs(self, pod: models.PodRow) -> None:
        target = self._target()
        row_ns = self._row_namespace(pod, "" if target is None else target[1]) or None
        container = pod.containers[0] if pod.containers else None
        self._push_logs(
            models.PodSource(
                pod_name=pod.name,
                container_name=container,
                all_containers=pod.containers,
                init_containers=pod.init_containers,
                ephemeral_containers=pod.ephemeral_containers,
            ),
            namespace=row_ns,
        )

    def _open_container_logs(self, container: models.ContainerRow) -> None:
        target = self._target()
        row_ns = self._row_namespace(container, "" if target is None else target[1]) or None
        pod_rows = [
            row
            for row in self._rows
            if isinstance(row, models.ContainerRow)
            and row.pod == container.pod
            and row.namespace == container.namespace
        ]
        siblings = tuple(row.name for row in pod_rows if row.container_kind == "container")
        init_names = tuple(row.name for row in pod_rows if row.container_kind == "init")
        ephemeral_names = tuple(row.name for row in pod_rows if row.container_kind == "ephemeral")
        self._push_logs(
            models.PodSource(
                pod_name=container.pod,
                container_name=container.name,
                all_containers=siblings,
                init_containers=init_names,
                ephemeral_containers=ephemeral_names,
            ),
            namespace=row_ns,
        )

    def _push_logs(self, source: models.LogSource, *, namespace: str | None = None) -> None:
        target = self._target()
        if target is None:
            self.notify("Context is not resolved", severity="error")
            return
        resolved_ns = namespace or target[1]
        self.app.push_screen(
            LogsScreen(
                context=target[0],
                namespace=resolved_ns,
                logs_source=source,
                kuno_config=self.kuno_app.kuno_config,
            )
        )

    def _navigate(
        self,
        view: models.ViewId,
        pod_name: str | None = None,
        *,
        pod_namespace: str | None = None,
        scope: _ViewScope | None = None,
    ) -> None:
        self._history.append(
            (self.current_view, self.container_pod_name, self.container_pod_namespace, self._scope)
        )
        self._activate(view, pod_name, pod_namespace=pod_namespace, scope=scope)

    def _activate(
        self,
        view: models.ViewId,
        pod_name: str | None,
        *,
        pod_namespace: str | None = None,
        scope: _ViewScope | None = None,
    ) -> None:
        self._stop_polling()
        self.workers.cancel_group(self, "watch")
        if self._flush_timer is not None:
            self._flush_timer.stop()
            self._flush_timer = None
        self.current_view = view
        self.container_pod_name = pod_name
        self.container_pod_namespace = pod_namespace
        self._scope = scope
        self.filter_bar_visible = False
        self.filter_query = ""
        if self.is_mounted:
            self._filter_area.display = False
            self._filter_input.value = ""
        self._sort_column = None
        self._sort_reverse = False
        self._detail_key = None
        self._detail_raw = None
        self._table_sync = None
        self._rows = []
        self._rows_by_key = {}
        self._raw_by_key = {}
        self._visible_keys = []
        if not self._restore_cached_view(view, pod_name):
            self._update_chrome()
        elif self._pending_focus_name is not None:
            self._focus_pending(self._pending_focus_name)
        self.refresh_current_view()

    def _restore_cached_view(self, view: models.ViewId, pod_name: str | None) -> bool:
        key = self._cache_key(view, pod_name)
        if key is not None and (cached := self._view_cache.get(key)) is not None:
            self._adopt(cached.items, cached.raw_by_key)
        elif view == models.ExplorerView.CONTAINERS and pod_name is not None:
            raw_pod = self._raw_for(
                models.ExplorerView.PODS, pod_name, self.container_pod_namespace
            )
            if raw_pod is None:
                return False
            rows: list[models.ResourceRow] = list(container_rows(raw_pod))
            self._adopt(rows, {pod_name: dict(raw_pod)})
        else:
            return False
        self._sync_table()
        self._update_chrome()
        self._update_info()
        return True

    def _set_target(self, context: str, namespace: str, *, all_namespaces: bool = False) -> None:
        self.all_namespaces = all_namespaces
        self.kuno_app.resolved_startup_config = models.StartupConfig(
            context=context,
            namespace=namespace,
            all_namespaces=all_namespaces,
            read_only=self.kuno_app.startup_config.read_only,
            kubeconfig=self.kuno_app.startup_config.kubeconfig,
        )

    def _enable_all_namespaces(self) -> None:
        target = self._target()
        if target is None:
            return
        self._set_target(target[0], target[1], all_namespaces=True)
        pod_name = (
            None if self.current_view is models.ExplorerView.CONTAINERS else self.container_pod_name
        )
        self._activate(self.current_view, pod_name)
        self.notify("All namespaces: on")

    def action_toggle_all_namespaces(self) -> None:
        target = self._target()
        if target is None:
            return
        new_state = not self.all_namespaces
        self._set_target(target[0], target[1], all_namespaces=new_state)
        pod_name = (
            None
            if new_state and self.current_view is models.ExplorerView.CONTAINERS
            else self.container_pod_name
        )
        pod_ns = None if pod_name is None else self.container_pod_namespace
        self._activate(self.current_view, pod_name, pod_namespace=pod_ns)
        self.notify("All namespaces: on" if new_state else "All namespaces: off")

    def _switch_context(self, context: str) -> None:
        self._view_cache.clear()
        remembered = self.kuno_app.state.namespace_for(context)
        self._set_target(context, "default" if remembered is None else remembered)
        self._namespaces_loaded_at = 0.0
        self.kuno_app.available_namespaces = []
        next_view = (
            models.ExplorerView.PODS
            if self.current_view is models.ExplorerView.CONTEXTS
            else self.current_view
        )
        self._activate(next_view, None)
        self.notify(f"Context: {context}")

    def _switch_namespace(self, namespace: str) -> None:
        resolved = self.kuno_app.resolved_startup_config
        if resolved is None or resolved.context is None:
            return
        self.kuno_app.state.remember_namespace(resolved.context, namespace)
        self._set_target(resolved.context, namespace, all_namespaces=False)
        self._activate(models.ExplorerView.PODS, None)
        self.notify(f"Namespace: {namespace}")

    def _object_ref(self, row: models.ResourceRow) -> tuple[models.ViewId, str]:
        if isinstance(row, models.ContainerRow):
            return models.ExplorerView.PODS, row.pod
        return self.current_view, row.name

    def _selection(self, capability: Capability) -> tuple[str, str, models.ResourceRow] | None:
        if not self._allow(capability):
            return None
        target = self._target()
        row = self._highlighted_row()
        if target is None or row is None:
            self.notify("Nothing selected", severity="warning")
            return None
        return target[0], target[1], row

    async def action_describe_selected(self) -> None:
        selection = self._selection("describe")
        if selection is None:
            return
        context, namespace, row = selection
        row_ns = self._row_namespace(row, namespace)
        view, name = self._object_ref(row)
        client = self.kuno_app.client(context)
        if (cached := self._raw_for(view, name, row_ns)) is not None:
            screen = DescribeScreen(describe_text=render_describe_text(cached), resource_name=name)
            self.app.push_screen(screen)
            self._load_describe_events(screen, client, view, row_ns, name)
            return
        try:
            raw, events = await asyncio.gather(
                read_resource_raw(client, view, row_ns, name),
                get_resource_events(client, view, row_ns, name),
            )
        except KubeApiError as error:
            self.notify(str(error), severity="error")
            return
        self.app.push_screen(
            DescribeScreen(
                describe_text=render_describe_text(raw), resource_name=name, events=events
            )
        )

    @work(exclusive=True, group="viewer-events")
    async def _load_describe_events(
        self,
        screen: DescribeScreen,
        client: KubeClient,
        view: models.ViewId,
        namespace: str,
        name: str,
    ) -> None:
        try:
            events = await get_resource_events(client, view, namespace, name)
        except KubeApiError as error:
            if screen.is_attached:
                screen.notify(str(error), severity="error")
            return
        if screen.is_attached:
            screen.set_events(events)

    async def action_yaml_selected(self) -> None:
        selection = self._selection("yaml")
        if selection is None:
            return
        context, namespace, row = selection
        row_ns = self._row_namespace(row, namespace)
        view, name = self._object_ref(row)
        client = self.kuno_app.client(context)
        cached = self._raw_for(view, name, row_ns)
        try:
            raw = (
                cached
                if cached is not None
                else await read_resource_raw(client, view, row_ns, name)
            )
        except KubeApiError as error:
            self.notify(str(error), severity="error")
            return
        clean = dump_resource_yaml(raw, strip_managed_fields=True)
        full = dump_resource_yaml(raw, strip_managed_fields=False)

        async def _reload_pair() -> tuple[str, str]:
            fresh = await read_resource_raw(client, view, row_ns, name)
            return (
                dump_resource_yaml(fresh, strip_managed_fields=True),
                dump_resource_yaml(fresh, strip_managed_fields=False),
            )

        self.app.push_screen(
            ManifestScreen(
                yaml_content=clean,
                raw_yaml_content=full,
                resource_name=name,
                reload_pair_fn=_reload_pair,
            )
        )

    async def action_decode_selected(self) -> None:
        target = self._target()
        row = self._highlighted_row()
        if target is None or row is None:
            self.notify("Nothing selected", severity="warning")
            return
        if not isinstance(row, (models.SecretRow, models.ConfigMapRow)):
            self.notify("Select a secret or configmap to decode", severity="warning")
            return
        context, fallback_ns = target
        row_ns = self._row_namespace(row, fallback_ns)
        client = self.kuno_app.client(context)
        raw = self._raw_for(self.current_view, row.name, row_ns)
        if raw is None:
            try:
                raw = await read_resource_raw(client, self.current_view, row_ns, row.name)
            except KubeApiError as error:
                self.notify(str(error), severity="error")
                return
        if isinstance(row, models.SecretRow):
            self.app.push_screen(SecretDecodeScreen(raw_secret=raw, resource_name=row.name))
        else:
            self.app.push_screen(ConfigMapDataScreen(raw_configmap=raw, resource_name=row.name))

    async def action_events_selected(self) -> None:
        """Live events of the selected object, or of the whole namespace when it has none."""
        target = self._target()
        if target is None:
            self.notify("Context is not resolved", severity="error")
            return
        context, namespace = target
        client = self.kuno_app.client(context)
        row = self._highlighted_row()
        if row is None or "events" not in self._active_view_spec().capabilities:
            self._open_namespace_events()
            return
        row_ns = self._row_namespace(row, namespace)
        view, name = self._object_ref(row)
        kind = resource_spec(view).k8s_kind
        self._open_events_screen(
            client=client,
            title=f"{view_spec(view).singular}/{name}",
            fetch=partial(get_resource_events_with_version, client, view, row_ns, name),
            watch_path=events_path(row_ns),
            watch_params={
                "fieldSelector": f"involvedObject.name={name},involvedObject.kind={kind}"
            },
        )

    def _open_namespace_events(self, *, warnings_only: bool = False) -> None:
        """Namespace-wide events (cluster-wide in all-namespaces mode)."""
        target = self._target()
        if target is None:
            self.notify("Context is not resolved", severity="error")
            return
        context, namespace = target
        client = self.kuno_app.client(context)
        watch_ns = None if self._effective_all_namespaces() else namespace
        scope = "all" if watch_ns is None else f"namespace/{watch_ns}"
        self._open_events_screen(
            client=client,
            title=scope,
            fetch=partial(list_events_with_version, client, watch_ns),
            watch_path=events_path(watch_ns),
            watch_params=None,
            warnings_only=warnings_only,
        )

    def _open_events_screen(
        self,
        *,
        client: KubeClient,
        title: str,
        fetch: Callable[[], Awaitable[tuple[list[models.EventSummary], str]]],
        watch_path: str,
        watch_params: Mapping[str, str] | None,
        warnings_only: bool = False,
    ) -> None:
        """Push a loading events screen, then fill it and follow the watch stream."""
        screen = EventsScreen(events=[], title=title, loading=True, warnings_only=warnings_only)
        self.app.push_screen(screen)
        self._load_events_screen(screen, client, fetch, watch_path, watch_params)

    @work(exclusive=True, group="viewer-events")
    async def _load_events_screen(
        self,
        screen: EventsScreen,
        client: KubeClient,
        fetch: Callable[[], Awaitable[tuple[list[models.EventSummary], str]]],
        watch_path: str,
        watch_params: Mapping[str, str] | None,
    ) -> None:
        try:
            events, resource_version = await fetch()
        except KubeApiError as error:
            if screen.is_attached:
                screen.notify(str(error), severity="error")
                screen.set_events([])
            return
        if not screen.is_attached:
            return
        screen.set_events(events)
        if resource_version == "":
            return
        screen.start_watch(
            partial(
                client.watch,
                watch_path,
                resource_version=resource_version,
                params=None if watch_params is None else dict(watch_params),
            ),
            parse_event_summary,
        )

    async def action_open_logs(self) -> None:
        if not self._allow("logs"):
            return
        match self._highlighted_row():
            case models.PodRow() as pod:
                self._push_pod_logs(pod)
            case models.ContainerRow() as container:
                self._open_container_logs(container)
            case (
                models.DeploymentRow()
                | models.StatefulSetRow()
                | models.DaemonSetRow()
                | models.JobRow()
            ) as workload:
                await self._workload_logs(workload)
            case _:
                self.notify("Select a pod, container or workload", severity="warning")

    async def action_open_deployment_logs(self) -> None:
        """Workload logs, resolving a pod's owning deployment/statefulset when needed."""
        if not self._allow("logs"):
            return
        match self._highlighted_row():
            case (
                models.DeploymentRow()
                | models.StatefulSetRow()
                | models.DaemonSetRow()
                | models.JobRow()
            ) as workload:
                await self._workload_logs(workload)
            case models.PodRow() as pod:
                await self._pod_owner_logs(pod)
            case _:
                self.notify(
                    "Select a pod, deployment, statefulset, daemonset or job", severity="warning"
                )

    async def _pod_owner_logs(self, pod: models.PodRow) -> None:
        target = self._target()
        if target is None:
            return
        context, namespace = target
        row_ns = self._row_namespace(pod, namespace)
        client = self.kuno_app.client(context)
        try:
            owner = await get_pod_workload(
                client,
                row_ns,
                pod.name,
                raw_pod=self._raw_for(models.ExplorerView.PODS, pod.name, row_ns),
            )
            if owner is None:
                self.notify(f"{pod.name} has no workload owner", severity="warning")
                return
            view, name = owner
            pods = await list_pods_for_workload(client, row_ns, view, name)
        except KubeApiError as error:
            self.notify(str(error), severity="error")
            return
        self._push_workload_logs(view, name, pods, row_ns)

    async def _workload_logs(
        self,
        row: (models.DeploymentRow | models.StatefulSetRow | models.DaemonSetRow | models.JobRow),
    ) -> None:
        target = self._target()
        if target is None:
            return
        row_ns = self._row_namespace(row, target[1])
        view = _workload_view(row)
        try:
            pods = await list_pods_for_workload(
                self.kuno_app.client(target[0]), row_ns, view, row.name
            )
        except KubeApiError as error:
            self.notify(str(error), severity="error")
            return
        self._push_workload_logs(view, row.name, pods, row_ns)

    def _push_workload_logs(
        self, view: models.ExplorerView, name: str, pods: list[str], namespace: str
    ) -> None:
        self._push_logs(
            models.WorkloadSource(
                workload_kind=_workload_kind(view),
                name=name,
                pod_names=tuple(pods),
                namespace=namespace,
            ),
            namespace=namespace,
        )

    def action_trigger_cronjob(self) -> None:
        if not self._require_writable("trigger cronjob"):
            return
        selection = self._selection("trigger")
        if selection is None:
            return
        _, namespace, row = selection
        if not isinstance(row, models.CronJobRow):
            self.notify("Select a cronjob", severity="warning")
            return
        row_ns = self._row_namespace(row, namespace)
        self._confirm_and_run(TriggerCronJobConfirm(row.name, row_ns))

    def action_toggle_suspend_cronjob(self) -> None:
        selection = self._selection("suspend")
        if selection is None:
            return
        _, namespace, row = selection
        if not isinstance(row, models.CronJobRow):
            self.notify("Select a cronjob", severity="warning")
            return
        suspend = not row.suspended
        if not self._require_writable("suspend cronjob" if suspend else "resume cronjob"):
            return
        row_ns = self._row_namespace(row, namespace)
        self._confirm_and_run(SuspendCronJobConfirm(row.name, row_ns, suspend))

    def action_context_s(self) -> None:
        caps = self._active_view_spec().capabilities
        if "shell" in caps:
            self.action_open_shell()
        elif "suspend" in caps:
            self.action_toggle_suspend_cronjob()

    def action_open_shell(self) -> None:
        self._run_shell_flow()

    async def _resolve_shell_target(
        self, row: models.ResourceRow, namespace: str
    ) -> tuple[str, str, str] | None:
        if isinstance(row, models.PodRow):
            containers = tuple(dict.fromkeys((*row.containers, *row.ephemeral_containers)))
            if not containers:
                self.notify("Pod has no containers", severity="warning")
                return None
            if len(containers) == 1:
                container = containers[0]
            else:
                picked = await self.app.push_screen_wait(
                    ContainerPickerScreen(row.name, containers)
                )
                if picked is None:
                    return None
                container = picked
            return row.name, container, self._row_namespace(row, namespace)
        if isinstance(row, models.ContainerRow):
            return row.pod, row.name, self._row_namespace(row, namespace)
        self.notify("Select a pod or container", severity="warning")
        return None

    @work(exclusive=True, group="shell")
    async def _run_shell_flow(self) -> None:
        if not self._require_writable("shell"):
            return
        selection = self._selection("shell")
        if selection is None:
            return
        context, namespace, row = selection
        resolved = await self._resolve_shell_target(row, namespace)
        if resolved is None:
            return
        pod_name, container, pod_ns = resolved
        try:
            cmd = build_exec_command(
                context=context,
                namespace=pod_ns,
                pod=pod_name,
                container=container,
                kubeconfig=self.kuno_app.startup_config.kubeconfig,
            )
        except KubectlNotFoundError as error:
            self.notify(str(error), severity="error")
            return
        try:
            with self.app.suspend():
                returncode = run_exec_session(cmd)
        except OSError as error:
            self.notify(str(error), severity="error")
            return
        if returncode != 0:
            self.notify(f"Shell exited with code {returncode}", severity="warning")
        self.refresh_current_view()

    def action_open_port_forward(self) -> None:
        self._run_port_forward_flow()

    @work(exclusive=True, group="portforward")
    async def _run_port_forward_flow(self) -> None:
        selection = self._selection("portforward")
        if selection is None:
            return
        context, namespace, row = selection
        if isinstance(row, models.PodRow):
            target, target_kind = f"pod/{row.name}", "pod"
        elif isinstance(row, models.ServiceRow):
            target, target_kind = f"svc/{row.name}", "service"
        else:
            self.notify("Select a pod or service", severity="warning")
            return
        row_ns = self._row_namespace(row, namespace)
        try:
            find_kubectl("port-forward")
        except KubectlNotFoundError as error:
            self.notify(str(error), severity="error")
            return
        ports = extract_target_ports(
            self._raw_for(self.current_view, row.name, row_ns),
            target_kind=target_kind,
        )
        request = await self.app.push_screen_wait(PortForwardScreen(target, row_ns, ports))
        if request is None:
            return
        try:
            pf_row = await self.kuno_app.port_forwards.start(
                context=context,
                namespace=row_ns,
                target=target,
                local_port=request.local_port,
                remote_port=request.remote_port,
                address=request.address,
                kubeconfig=self.kuno_app.startup_config.kubeconfig,
            )
        except (KubectlNotFoundError, PortForwardError, ValueError, OSError) as error:
            self.notify(str(error), severity="error")
            return
        bound = f"{pf_row.address}:{pf_row.local_port or 'auto'}"
        self.notify(f"Forwarding {bound} -> {target}:{pf_row.remote_port} (:pf to manage)")
        self._update_chrome()

    def action_delete_selected(self) -> None:
        if self.current_view is models.ExplorerView.PORTFORWARDS:
            row = self._highlighted_row()
            if not isinstance(row, models.PortForwardRow):
                self.notify("Nothing selected", severity="warning")
                return
            self._stop_port_forward(row)
            return
        if not self._require_writable("delete"):
            return
        selection = self._selection("delete")
        if selection is not None:
            _, namespace, row = selection
            row_ns = self._row_namespace(row, namespace)
            self._confirm_and_run(DeleteConfirm(self.current_view, row.name, row_ns))

    @work(exclusive=True, group="portforward-stop")
    async def _stop_port_forward(self, row: models.PortForwardRow) -> None:
        await self.kuno_app.port_forwards.stop(row.tunnel_id)
        bound = f"{row.address}:{row.local_port or 'auto'}"
        self.notify(f"Stopped port-forward {row.name} ({bound} -> {row.remote_port})")
        self.refresh_current_view()
        self._update_chrome()

    def action_restart_selected(self) -> None:
        if not self._require_writable("restart"):
            return
        selection = self._selection("restart")
        if selection is not None and isinstance(self.current_view, models.ExplorerView):
            _, namespace, row = selection
            row_ns = self._row_namespace(row, namespace)
            self._confirm_and_run(RestartConfirm(self.current_view, row.name, row_ns))

    def action_clear_failed(self) -> None:
        self._start_clear("Failed")

    @work(exclusive=True, group="clear")
    async def _start_clear(self, status: models.ClearPodStatus) -> None:
        if not self._require_writable(f"clear {status.lower()} pods"):
            return
        target = self._target()
        if target is None:
            return
        context, namespace = target
        pairs = (
            [
                (self._row_namespace(row, namespace), row.name)
                for row in self._rows
                if isinstance(row, models.PodRow) and row.status == status
            ]
            if self.current_view is models.ExplorerView.PODS
            else []
        )
        if not pairs:
            try:
                list_ns = self._effective_namespace(models.ExplorerView.PODS)
                result = await list_resources(
                    self.kuno_app.client(context), models.ExplorerView.PODS, list_ns
                )
            except (KubeApiError, UnknownContextError) as error:
                self.notify(str(error), severity="error")
                return
            pairs = [
                (self._row_namespace(row, namespace), row.name)
                for row in result.items
                if isinstance(row, models.PodRow) and row.status == status
            ]
        if not pairs:
            scope = "all namespaces" if self.all_namespaces else namespace
            self.notify(f"No {status} pods in {scope}", severity="warning")
            return
        grouped: dict[str, list[str]] = {}
        for row_ns, pod_name in pairs:
            grouped.setdefault(row_ns, []).append(pod_name)
        if len(grouped) == 1:
            only_ns, only_names = next(iter(grouped.items()))
            self._confirm_and_run(ClearPodsConfirm(status, tuple(sorted(only_names)), only_ns))
            return
        by_ns = tuple((ns, tuple(sorted(names))) for ns, names in sorted(grouped.items()))
        display_names = tuple(f"{ns}/{name}" for ns, names in by_ns for name in names)
        self._confirm_and_run(ClearPodsConfirm(status, display_names, "all", by_namespace=by_ns))

    @work(exclusive=True, group="mutate")
    async def _confirm_and_run(self, action: ConfirmAction) -> None:
        title, message = _confirmation(action)
        if not await self.app.push_screen_wait(ConfirmActionScreen(title, message)):
            return
        target = self._target()
        if target is None:
            return
        client = self.kuno_app.client(target[0])
        pending_key: str | None = None
        try:
            match action:
                case DeleteConfirm(view=view, name=name, namespace=namespace):
                    pending_key = (
                        f"{namespace}/{name}"
                        if self.all_namespaces and self._is_namespaced_view(view) and namespace
                        else name
                    )
                    self._pending.add(pending_key)
                    self._sync_table()
                    await delete_resource(client, view, namespace, name)
                    self.notify(f"Deleted {view_spec(view).singular}/{name}")
                case RestartConfirm(view=view, name=name, namespace=namespace):
                    await restart_resource(client, view, namespace, name)
                    self.notify(f"Restarted {view_spec(view).singular}/{name}")
                case ClearPodsConfirm() as clear:
                    self.notify(await self._delete_clear_pods(client, clear))
                case TriggerCronJobConfirm(name=name, namespace=namespace):
                    job_name = await trigger_cronjob(
                        client,
                        namespace,
                        name,
                        raw_cronjob=self._raw_for(models.ExplorerView.CRONJOBS, name, namespace),
                    )
                    self.notify(f"Triggered job/{job_name}")
                case SuspendCronJobConfirm(name=name, namespace=namespace, suspend=suspend):
                    await set_cronjob_suspended(client, namespace, name, suspend=suspend)
                    verb = "Suspended" if suspend else "Resumed"
                    self.notify(f"{verb} cronjob/{name}")
        except ValueError as error:
            self.notify(str(error), severity="error")
        except KubeApiError as error:
            if pending_key is not None:
                self._pending.discard(pending_key)
                self._sync_table()
            self.notify(str(error), severity="error")
        finally:
            self.refresh_current_view()

    async def _delete_clear_pods(self, client: KubeClient, action: ClearPodsConfirm) -> str:
        if action.by_namespace:
            deleted: list[str] = []
            failed: list[tuple[str, str]] = []
            for ns, ns_names in action.by_namespace:
                part = await delete_pods(client, ns, ns_names)
                deleted.extend(f"{ns}/{name}" for name in part.deleted)
                failed.extend((f"{ns}/{name}", err) for name, err in part.failed)
            result = DeletePodsResult(deleted=tuple(deleted), failed=tuple(failed))
        else:
            result = await delete_pods(client, action.namespace, action.names)
        return _clear_summary(action.status, result)

    def action_refresh_pods(self) -> None:
        self.refresh_current_view()

    def action_toggle_info(self) -> None:
        self._set_info_visible(visible=not self.info_visible)

    def _set_info_visible(self, *, visible: bool) -> None:
        self.info_visible = visible
        self._info_panel.display = visible
        self._detail_key = None
        self._detail_raw = None
        self._update_info()

    def action_toggle_hidden_namespaces(self) -> None:
        self.show_hidden_namespaces = not self.show_hidden_namespaces
        state = "shown" if self.show_hidden_namespaces else "hidden"
        self.notify(f"Hidden namespaces {state}")
        self.refresh_current_view()

    def action_toggle_favorite(self) -> None:
        """Pin or unpin the selected context/namespace in the local config.

        Favorites are a local preference, so this stays available in read-only mode.
        """
        row = self._highlighted_row()
        config = self.kuno_app.kuno_config
        if isinstance(row, models.ContextRow):
            config.favorite_contexts = _toggled(config.favorite_contexts, row.name)
            name = row.name
            pinned = name in config.favorite_contexts
        elif isinstance(row, models.NamespaceRow):
            config.favorite_namespaces = _toggled(config.favorite_namespaces, row.name)
            name = row.name
            pinned = name in config.favorite_namespaces
        else:
            self.notify(
                f"Not available in {view_spec(self.current_view).title.lower()}",
                severity="warning",
            )
            return
        try:
            save_config(config)
        except OSError as error:
            self.notify(f"Could not save favorites: {error}", severity="warning")
            return
        cache_key = self._cache_key(self.current_view, self.container_pod_name)
        if cache_key is not None:
            self._view_cache.pop(cache_key, None)
        self.notify(f"Pinned {name}" if pinned else f"Unpinned {name}")
        self.refresh_current_view()

    def action_cycle_sort(self) -> None:
        keys = tuple(self._active_view_spec().sort_keys)
        if not keys:
            self.notify("Nothing to sort in this view", severity="warning")
            return
        if self._sort_column is None:
            self._sort_column, self._sort_reverse = keys[0], False
        elif not self._sort_reverse:
            self._sort_reverse = True
        else:
            index = keys.index(self._sort_column) + 1
            self._sort_column = keys[index] if index < len(keys) else None
            self._sort_reverse = False
        direction = "desc" if self._sort_reverse else "asc"
        label = "default" if self._sort_column is None else f"{self._sort_column} {direction}"
        self.notify(f"Sort: {label}")
        self._sync_table()
        self._update_chrome()

    def action_move_row(self, step: int) -> None:
        if step > 0:
            self._table.action_cursor_down()
        else:
            self._table.action_cursor_up()

    def action_jump_edge(self, edge: str) -> None:
        row = 0 if edge == "top" else max(self._table.row_count - 1, 0)
        self._table.move_cursor(row=row, animate=False)

    def action_open_view(self, view: str) -> None:
        self._navigate(models.ExplorerView(view))

    def action_go_back(self) -> None:
        if not self._history:
            self.notify("Already at the first view", severity="warning")
            return
        view, pod_name, pod_namespace, scope = self._history.pop()
        self._activate(view, pod_name, pod_namespace=pod_namespace, scope=scope)

    def action_show_shortcuts(self) -> None:
        self.app.push_screen(
            ShortcutScreen(self.current_view, aliases=self.kuno_app.kuno_config.aliases)
        )

    def action_open_filter_bar(self) -> None:
        self.filter_bar_visible = True
        self._filter_area.display = True
        self._filter_input.value = self.filter_query
        self._filter_input.cursor_position = len(self.filter_query)
        self._filter_input.focus()

    def _clear_filter(self) -> None:
        self.filter_bar_visible = False
        self.filter_query = ""
        self._filter_area.display = False
        self._filter_input.value = ""
        self._sync_table()
        self._update_chrome()
        self._table.focus()

    def action_handle_escape(self) -> None:
        if self.command_bar_visible:
            self.action_close_command_bar()
            return
        if self.filter_bar_visible or self.filter_query:
            self._clear_filter()

    def action_open_command_bar(self) -> None:
        self.command_bar_visible = True
        self._command_area.display = True
        self._input.focus()

    def action_close_command_bar(self) -> None:
        if not self.command_bar_visible:
            return
        self.command_bar_visible = False
        self._command_area.display = False
        self._suggestions.display = False
        self._input.value = ""
        self.command_suggestions = []
        self.command_suggestion_index = 0
        self._suggestion_picked = False
        self._table.focus()

    def action_command_tab(self) -> None:
        if self.command_bar_visible and self._input.has_focus:
            choice = self._selected_suggestion()
            if choice is not None:
                self._input.value = choice
                self._input.cursor_position = len(choice)
                self._suggestion_picked = False
            return
        self.focus_next()

    def _selected_suggestion(self) -> str | None:
        if not self.command_suggestions:
            return None
        index = min(self.command_suggestion_index, len(self.command_suggestions) - 1)
        return self.command_suggestions[index]

    def _move_suggestion(self, step: int) -> None:
        total = len(self.command_suggestions)
        if total == 0:
            return
        self._suggestion_picked = True
        self.command_suggestion_index = (self.command_suggestion_index + step) % total
        self._render_suggestions()

    def _render_suggestions(self) -> None:
        total = len(self.command_suggestions)
        self._suggestions.display = self.command_bar_visible and total > 0
        if total == 0:
            self._suggestions.update("")
            return
        start = min(max(self.command_suggestion_index - MAX_SUGGESTIONS + 1, 0), total - 1)
        end = min(start + MAX_SUGGESTIONS, total)
        text = Text()
        for index in range(start, end):
            picked = index == self.command_suggestion_index
            marker = "\u25b8 " if picked else "  "
            suggestion = self.command_suggestions[index]
            text.append(f"{marker}{suggestion}", style="reverse" if picked else "")
            if index < end - 1:
                text.append("\n")
        self._suggestions.update(text)

    @on(Input.Changed, "#filter-input")
    def _filter_changed(self, event: Input.Changed) -> None:
        if event.value == self.filter_query:
            return
        self.filter_query = event.value
        self._sync_table()
        self._update_chrome()

    @on(Input.Submitted, "#filter-input")
    def _filter_submitted(self, event: Input.Submitted) -> None:
        self.filter_query = event.value
        self.filter_bar_visible = False
        self._filter_area.display = False
        self._sync_table()
        self._update_chrome()
        self._table.focus()

    @on(Input.Changed, "#command-input")
    def _command_changed(self, event: Input.Changed) -> None:
        self._suggestion_picked = False
        self.command_suggestions = commands.suggest_commands(
            event.value,
            contexts=self.kuno_app.available_contexts,
            namespaces=self.kuno_app.available_namespaces,
            themes=list(self.app.available_themes),
            aliases=self.kuno_app.kuno_config.aliases,
        )
        self.command_suggestion_index = 0
        self._render_suggestions()

    @on(Input.Submitted, "#command-input")
    def _command_submitted(self, event: Input.Submitted) -> None:
        choice = self._selected_suggestion() if self._suggestion_picked else None
        self.execute_command(event.value if choice is None else choice)

    def on_key(self, event: events.Key) -> None:
        if self.command_bar_visible and self._input.has_focus:
            if event.key == "down":
                self._move_suggestion(1)
            elif event.key == "up":
                self._move_suggestion(-1)
            else:
                return
            event.stop()
            return
        if self.filter_bar_visible and self._filter_input.has_focus:
            return
        if not self.command_bar_visible and isinstance(self.current_view, str):
            matched = self._extra_action_for_key(event)
            if matched is not None:
                extra, action = matched
                event.stop()
                self._start_extra_action(extra, action)

    def _extra_action_for_key(
        self, event: events.Key
    ) -> tuple[ExtraResourceSpec, ResourceAction] | None:
        if not isinstance(self.current_view, str):
            return None
        extra = get_registry().get_view(self.current_view)
        if extra is None:
            return None
        for action in extra.actions:
            if action.key == event.key or (
                event.character is not None and action.key == event.character
            ):
                return extra, action
        return None

    def _build_action_context(self, row: models.CustomRow) -> ActionContext | None:
        target = self._target()
        if target is None:
            return None
        context, namespace = target
        row_ns = self._row_namespace(row, namespace)
        raw = row.raw or self._raw_for(self.current_view, row.name, row_ns) or {}

        def _navigate(view: models.ViewId, select_name: str | None = None) -> None:
            self._pending_focus_name = select_name
            self._navigate(view)

        def _notify(message: str, severity: str = "information") -> None:
            level: SeverityLevel = (
                severity if severity in ("information", "warning", "error") else "information"
            )
            self.notify(message, severity=level)

        def _open_text(title: str, content: str, syntax: str) -> None:
            self.app.push_screen(
                ManifestScreen(
                    yaml_content=content,
                    resource_name=title,
                    syntax_name=syntax,
                    kind_label=title.split(" \u2014 ", maxsplit=1)[0],
                )
            )

        return ActionContext(
            client=self.kuno_app.client(context),
            namespace=row_ns,
            name=row.name,
            raw=raw,
            row=row,
            navigate=_navigate,
            open_logs=partial(self._push_logs, namespace=row_ns),
            notify=_notify,
            open_text=_open_text,
            context=context,
            read_only=self.kuno_app.is_read_only(context),
        )

    def _start_extra_action(self, extra: ExtraResourceSpec, action: ResourceAction) -> None:
        if action.mutating and not self._require_writable(action.label.lower()):
            return
        row = self._highlighted_row()
        if not isinstance(row, models.CustomRow):
            self.notify("Nothing selected", severity="warning")
            return
        if action.confirm_title is not None:
            self._confirm_extra_action(extra, action, row)
            return
        self._run_extra_handler(extra, row, action.handler, refresh_after=action.refresh_after)

    @work(exclusive=True, group="mutate")
    async def _confirm_extra_action(
        self, extra: ExtraResourceSpec, action: ResourceAction, row: models.CustomRow
    ) -> None:
        title = action.confirm_title or action.label
        message = action.confirm_message or f"Run {action.label.lower()} on {row.name}?"
        if not await self.app.push_screen_wait(ConfirmActionScreen(title, message)):
            return
        await self._execute_extra_handler(
            extra, row, action.handler, refresh_after=action.refresh_after
        )

    @work(exclusive=True, group="extra-action")
    async def _run_extra_handler(
        self,
        extra: ExtraResourceSpec,
        row: models.CustomRow,
        handler: Callable[[ActionContext], Awaitable[str | None]],
        *,
        refresh_after: bool,
    ) -> None:
        await self._execute_extra_handler(extra, row, handler, refresh_after=refresh_after)

    async def _execute_extra_handler(
        self,
        _extra: ExtraResourceSpec,
        row: models.CustomRow,
        handler: Callable[[ActionContext], Awaitable[str | None]],
        *,
        refresh_after: bool,
    ) -> None:
        ctx = self._build_action_context(row)
        if ctx is None:
            self.notify("Context is not resolved", severity="error")
            return
        try:
            message = await handler(ctx)
        except KubeApiError as error:
            self.notify(str(error), severity="error")
            return
        if message is not None and message != "":
            self.notify(message)
        if refresh_after:
            self.refresh_current_view()

    def execute_command(self, raw: str) -> None:
        try:
            command = commands.parse_command(raw, aliases=self.kuno_app.kuno_config.aliases)
        except ValueError as error:
            self.notify(str(error), severity="error")
            return
        self.action_close_command_bar()
        self._route(command)

    def _route(self, command: commands.Command) -> None:
        match command:
            case commands.SwitchViewCmd(view=view):
                self._navigate(view)
            case commands.ExtraActionCmd(action_command=cmd):
                self._run_extra_command(cmd)
            case commands.SwitchContextCmd(context=context):
                self._switch_context(context)
            case commands.SwitchNamespaceCmd(namespace=namespace, all_namespaces=all_ns):
                if all_ns:
                    self._enable_all_namespaces()
                elif namespace is None:
                    self._navigate(models.ExplorerView.NAMESPACES)
                else:
                    self._switch_namespace(namespace)
            case commands.ClearPodsCmd(status=status):
                self._start_clear(status)
            case commands.SetInfoCmd(visible=visible):
                self._set_info_visible(visible=visible)
            case commands.SetThemeCmd(theme=theme):
                self.kuno_app.set_theme(DEFAULT_THEME if theme is None else theme)
            case commands.SimpleCmd(action=action):
                self._run_simple(action)
            case _:
                assert_never(command)

    def _run_extra_command(self, command_name: str) -> None:
        extra = (
            get_registry().get_view(self.current_view)
            if isinstance(self.current_view, str)
            else None
        )
        if extra is not None:
            for action in extra.actions:
                if action.command is not None and action.command.strip().lower() == command_name:
                    self._start_extra_action(extra, action)
                    return
        self.notify(
            f"Not available in {view_spec(self.current_view).title.lower()}", severity="warning"
        )

    def _run_simple(self, action: commands.SimpleAction) -> None:
        match action:
            case "logs" | "yaml" | "describe" | "events" | "overview":
                self._run_viewer(action)
            case "delete" | "restart" | "shell":
                self._run_row_action(action)
            case "trigger" | "suspend":
                self._run_cronjob_action(action)
            case "config":
                self.app.push_screen(
                    ConfigScreen(
                        kuno_config=self.kuno_app.kuno_config,
                        app_themes=list(self.app.available_themes),
                    )
                )
            case "back":
                self.action_go_back()
            case "refresh":
                self.action_refresh_pods()
            case "keys":
                footer = self.query_one(Footer)
                footer.display = not footer.display
            case "about":
                self.app.push_screen(AboutScreen())
            case "version":
                self.notify(f"kuno {_version()}")
            case "help":
                self.app.push_screen(
                    ShortcutScreen(
                        self.current_view,
                        "explorer",
                        aliases=self.kuno_app.kuno_config.aliases,
                    )
                )
            case "quit":
                self.run_worker(self.app.action_quit(), group="quit", exclusive=True)

    def _run_row_action(self, action: Literal["delete", "restart", "shell"]) -> None:
        if action == "delete":
            self.action_delete_selected()
        elif action == "restart":
            self.action_restart_selected()
        else:
            self.action_open_shell()

    def _run_cronjob_action(self, action: Literal["trigger", "suspend"]) -> None:
        if action == "trigger":
            self.action_trigger_cronjob()
        else:
            self.action_toggle_suspend_cronjob()

    def _run_viewer(self, action: ViewerAction) -> None:
        match action:
            case "logs":
                self.run_worker(self.action_open_logs(), group="viewer", exclusive=True)
            case "yaml":
                self.run_worker(self.action_yaml_selected(), group="viewer", exclusive=True)
            case "describe":
                self.run_worker(self.action_describe_selected(), group="viewer", exclusive=True)
            case "events":
                self.run_worker(self.action_events_selected(), group="viewer", exclusive=True)
            case "overview":
                self.action_open_overview()

    def action_open_overview(self) -> None:
        """Push the read-only cluster health overview for the active scope."""
        target = self._target()
        if target is None:
            self.notify("Context is not resolved", severity="error")
            return
        context, namespace = target
        self.app.push_screen(
            OverviewScreen(
                fetch_fn=partial(
                    fetch_overview,
                    self.kuno_app.client(context),
                    context=context,
                    namespace=namespace,
                    all_namespaces=self._effective_all_namespaces(),
                ),
                on_jump=self._handle_overview_jump,
            )
        )

    def _handle_overview_jump(self, target: str) -> None:
        """Route an overview quick-jump onto the explorer view it names."""
        if target == "nodes":
            self._navigate(models.ExplorerView.NODES)
        elif target == "warnings":
            self._open_namespace_events(warnings_only=True)
        else:
            self._navigate(models.ExplorerView.PODS)


def _toggled(names: tuple[str, ...], name: str) -> tuple[str, ...]:
    """``names`` without ``name`` when it is there, with it appended otherwise."""
    if name in names:
        return tuple(item for item in names if item != name)
    return (*names, name)


def _object_name(obj: Mapping[str, object]) -> str | None:
    metadata = obj.get("metadata")
    if not isinstance(metadata, Mapping):
        return None
    name = metadata.get("name")
    return name if isinstance(name, str) else None


def _object_namespace(obj: Mapping[str, object]) -> str:
    metadata = obj.get("metadata")
    if not isinstance(metadata, Mapping):
        return ""
    namespace = metadata.get("namespace")
    return namespace if isinstance(namespace, str) else ""


def _workload_view(
    row: (models.DeploymentRow | models.StatefulSetRow | models.DaemonSetRow | models.JobRow),
) -> models.ExplorerView:
    if isinstance(row, models.DeploymentRow):
        return models.ExplorerView.DEPLOYMENTS
    if isinstance(row, models.StatefulSetRow):
        return models.ExplorerView.STATEFULSETS
    if isinstance(row, models.DaemonSetRow):
        return models.ExplorerView.DAEMONSETS
    return models.ExplorerView.JOBS


def _workload_kind(view: models.ExplorerView) -> WorkloadKind:
    if view is models.ExplorerView.DEPLOYMENTS:
        return "deployment"
    if view is models.ExplorerView.STATEFULSETS:
        return "statefulset"
    if view is models.ExplorerView.DAEMONSETS:
        return "daemonset"
    return "job"


def _confirmation(action: ConfirmAction) -> tuple[str, str]:
    match action:
        case DeleteConfirm(view=view, name=name, namespace=namespace):
            return (
                f"Delete {view_spec(view).singular}/{name}",
                f"in {namespace}. This cannot be undone.",
            )
        case RestartConfirm(view=view, name=name, namespace=namespace):
            return (
                f"Restart {view_spec(view).singular}/{name}",
                f"rolls out fresh pods in {namespace}.",
            )
        case ClearPodsConfirm(status=status, names=names, namespace=namespace):
            scope = "across all namespaces" if namespace == "all" else f"in {namespace}"
            return (
                f"Delete {len(names)} {status.lower()} pods",
                f"{scope}. This cannot be undone.",
            )
        case TriggerCronJobConfirm(name=name, namespace=namespace):
            return (
                f"Trigger cronjob/{name}",
                f"creates a manual Job in {namespace}.",
            )
        case SuspendCronJobConfirm(name=name, namespace=namespace, suspend=suspend):
            verb = "Suspend" if suspend else "Resume"
            effect = "pauses" if suspend else "resumes"
            return (
                f"{verb} cronjob/{name}",
                f"{effect} scheduled runs in {namespace}.",
            )
    assert_never(action)


def _clear_summary(status: models.ClearPodStatus, result: DeletePodsResult) -> str:
    deleted = len(result.deleted)
    if not result.failed:
        return f"Deleted {deleted} {status.lower()} pods"
    return f"Deleted {deleted}, {len(result.failed)} failed: {result.failed[0][1]}"


def _version() -> str:
    try:
        return package_version("kuno")
    except PackageNotFoundError:
        return "dev"
