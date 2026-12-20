"""Cluster overview dashboard screen."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual import work
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Footer, Static
from typing_extensions import override

from kuno.k8s.client import KubeApiError
from kuno.k8s.quantities import format_age, format_cpu, format_memory, format_use_pct
from kuno.ui.chrome import KunoScreen

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from textual.app import ComposeResult
    from textual.binding import BindingType

    from kuno.models import ClusterOverview, EventSummary

_REASON_WIDTH = 16
_OBJECT_WIDTH = 24
_COUNT_WIDTH = 5
_AGE_WIDTH = 6
_MESSAGE_WIDTH = 48


def _clip(text: str, limit: int) -> str:
    single = " ".join(text.splitlines()) if "\n" in text or "\r" in text else text
    return single if len(single) <= limit else f"{single[: limit - 3]}..."


def _format_nodes_card(overview: ClusterOverview) -> str:
    if overview.nodes_total is None:
        lines = ["Unavailable", "Ready: -"]
    else:
        lines = [
            f"Ready: {overview.nodes_ready}/{overview.nodes_total}",
            f"NotReady: {overview.nodes_not_ready}",
        ]
    lines.append(f"CPU: {format_use_pct(overview.cpu_use_m, overview.cpu_cap_m, format_cpu)}")
    lines.append(f"Mem: {format_use_pct(overview.mem_use_b, overview.mem_cap_b, format_memory)}")
    return "\n".join(lines)


def _format_pods_card(overview: ClusterOverview) -> str:
    return "\n".join(
        (
            f"Total:     {overview.pods_total}",
            f"Running:   {overview.pods_running}",
            f"Pending:   {overview.pods_pending}",
            f"Failed:    {overview.pods_failed}",
            f"Succeeded: {overview.pods_succeeded}",
            f"Other:     {overview.pods_other}",
        )
    )


def _format_warnings_card(overview: ClusterOverview) -> str:
    lines = [
        f"Warnings: {overview.warnings_total}",
        f"Recent:   {len(overview.recent_warnings)}",
    ]
    lines.extend(overview.notes)
    return "\n".join(lines)


def _warning_row(event: EventSummary) -> tuple[str | Text, str, str, str, str]:
    obj = f"{event.object_kind}/{event.object_name}" if event.object_kind else event.object_name
    return (
        Text(_clip(event.reason, _REASON_WIDTH), style="bold yellow"),
        _clip(obj, _OBJECT_WIDTH),
        str(event.count),
        format_age(event.age_seconds),
        _clip(event.message, _MESSAGE_WIDTH),
    )


class OverviewScreen(KunoScreen[None]):
    """Read-only cluster health overview with quick jumps to core views."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "close", "Back"),
        ("backspace", "close", "Back"),
        ("r", "refresh", "Refresh"),
        ("p", "jump('pods')", "Pods"),
        ("n", "jump('nodes')", "Nodes"),
        ("e", "jump('warnings')", "Warnings"),
    ]

    def __init__(
        self,
        *,
        fetch_fn: Callable[[], Awaitable[ClusterOverview]],
        title: str = "Overview",
        on_jump: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__()
        self._fetch_fn = fetch_fn
        self._title = title
        self._on_jump = on_jump
        self._nodes_card = Static("", id="overview-nodes", classes="overview-card", markup=False)
        self._pods_card = Static("", id="overview-pods", classes="overview-card", markup=False)
        self._warnings_card = Static(
            "", id="overview-warnings", classes="overview-card", markup=False
        )
        self._table = DataTable[str | Text](id="overview-warnings-table")
        self._events_panel = Vertical(self._table, id="overview-events-panel")

    @override
    def compose(self) -> ComposeResult:
        yield from self.compose_header()
        with Horizontal(id="overview-cards"):
            yield self._nodes_card
            yield self._pods_card
            yield self._warnings_card
        yield self._events_panel
        yield Footer()

    def _scope_label(self) -> str:
        resolved = self.kuno_app.resolved_startup_config
        config = self.kuno_app.startup_config if resolved is None else resolved
        if config.all_namespaces:
            return "all"
        return config.namespace or self._title

    def on_mount(self) -> None:
        self.update_status()
        self.update_breadcrumb(
            [("overview", "breadcrumb"), (self._scope_label(), "breadcrumb-active")]
        )
        self._nodes_card.border_title = "Nodes"
        self._pods_card.border_title = "Pods"
        self._warnings_card.border_title = "Warnings"
        self._events_panel.border_title = "Recent Warnings"
        self._table.cursor_type = "row"
        self._table.zebra_stripes = True
        self._table.add_column("Reason", width=_REASON_WIDTH, key="reason")
        self._table.add_column("Object", width=_OBJECT_WIDTH, key="object")
        self._table.add_column("Count", width=_COUNT_WIDTH, key="count")
        self._table.add_column("Age", width=_AGE_WIDTH, key="age")
        self._table.add_column("Message", width=_MESSAGE_WIDTH, key="message")
        self._show_loading()
        self._load()

    def _show_loading(self) -> None:
        self._nodes_card.update("Loading...")
        self._pods_card.update("Loading...")
        self._warnings_card.update("Loading...")

    def _apply_overview(self, overview: ClusterOverview) -> None:
        scope = "all" if overview.all_namespaces else (overview.namespace or self._title)
        self.update_breadcrumb([("overview", "breadcrumb"), (scope, "breadcrumb-active")])
        self._nodes_card.update(_format_nodes_card(overview))
        self._pods_card.update(_format_pods_card(overview))
        self._warnings_card.update(_format_warnings_card(overview))
        self._table.clear(columns=False)
        for event in overview.recent_warnings:
            self._table.add_row(*_warning_row(event), key=event.name)

    def _show_error(self, message: str) -> None:
        self._nodes_card.update(f"Error: {message}")
        self._pods_card.update("-")
        self._warnings_card.update("-")
        self._table.clear(columns=False)

    @work(exclusive=True, group="overview-load")
    async def _load(self) -> None:
        try:
            overview = await self._fetch_fn()
        except KubeApiError as error:
            if not self.is_attached:
                return
            self.notify(str(error), severity="error")
            self._show_error(str(error))
            return
        if not self.is_attached:
            return
        self._apply_overview(overview)

    def action_refresh(self) -> None:
        self._show_loading()
        self._load()

    def action_jump(self, target: str) -> None:
        self.app.pop_screen()
        if self._on_jump is not None:
            self._on_jump(target)

    def action_close(self) -> None:
        self.app.pop_screen()
