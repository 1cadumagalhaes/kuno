"""Live logs screen for one pod, one container or a workload's replicas."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, ClassVar

from textual import work
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Footer, Input, Static
from typing_extensions import override

from kuno.config import save_config
from kuno.k8s.client import KubeApiError
from kuno.k8s.quantities import parse_since_duration
from kuno.k8s.resources import read_pod_logs, stream_pod_logs
from kuno.logs import LogMode, LogStore, format_parsed_plain
from kuno.models import PodSource, WorkloadSource
from kuno.ui.chrome import KunoScreen
from kuno.ui.log_view import LogView

if TYPE_CHECKING:
    from collections.abc import Sequence

    from textual.app import ComposeResult
    from textual.binding import BindingType
    from textual.events import Click, Key
    from textual.worker import Worker

    from kuno.config import KunoConfig
    from kuno.k8s.client import KubeClient
    from kuno.models import LogSource

_FLUSH_SECONDS = 0.03
_STREAM_GROUP = "logs-stream"


def _cycle(options: Sequence[str], current: str | None, step: int) -> str | None:
    if not options:
        return None
    index = options.index(current) if current is not None and current in options else 0
    return options[(index + step) % len(options)]


class LogsScreen(KunoScreen[None]):
    """Follow one pod, one container, or every replica of a workload."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("y", "copy('rendered')", "Copy"),
        ("ctrl+c", "copy('raw')", "Raw"),
        ("f", "toggle_follow", "Follow"),
        Binding("p", "toggle_previous", "Previous"),
        ("m", "cycle_mode", "Mode"),
        ("t", "toggle_timestamps", "Timestamps"),
        ("w", "toggle_wrap", "Wrap"),
        ("r", "reload", "Reload"),
        ("d", "toggle_detail", "Detail"),
        ("slash", "focus_input('filter')", "Filter"),
        ("s", "focus_input('since')", "Since"),
        ("ctrl+u", "clear_filter", ""),
        ("backspace", "back", ""),
        ("j", "select(1)", ""),
        ("k", "select(-1)", ""),
        ("down", "select(1)", ""),
        ("up", "select(-1)", ""),
        ("pagedown", "page(1)", ""),
        ("pageup", "page(-1)", ""),
        ("g", "jump('top')", "Top"),
        ("G", "jump('bottom')", "Bottom"),
        ("home", "jump('top')", ""),
        ("end", "jump('bottom')", ""),
        ("left", "scroll_x(-8)", ""),
        ("right", "scroll_x(8)", ""),
        ("h", "scroll_x(-8)", ""),
        ("l", "scroll_x(8)", ""),
        ("ctrl+h", "container(-1)", ""),
        ("ctrl+l", "container(1)", ""),
        ("bracketleft", "replica(-1)", ""),
        Binding("bracketright", "replica(1)", "Next pod", key_display="]"),
        ("a", "all_replicas", ""),
    ]

    def __init__(
        self,
        *,
        context: str,
        namespace: str,
        logs_source: LogSource,
        kuno_config: KunoConfig,
    ) -> None:
        super().__init__()
        source = logs_source
        self.context = context
        self.namespace = namespace
        self.logs_source = logs_source
        self.kuno_config = kuno_config
        self.focused_pod: str | None = None
        self.container_name = source.container_name if isinstance(source, PodSource) else None
        self.mode = kuno_config.log_mode
        self.follow_enabled = True
        self.previous_enabled = False
        self.wrap_enabled = kuno_config.wrap_logs
        self.timestamps_enabled = kuno_config.timestamps_enabled
        self.since_text = ""
        self.details_visible = False
        self.selected_visible_index = 0
        self._store = LogStore()
        self._pending_stream_lines: list[str] = []
        self._stream_workers: list[Worker[None]] = []
        self._log_view = LogView(
            store=self._store, mode=self.mode, wrap=self.wrap_enabled, id="logs-output"
        )
        self._since = Input(placeholder="since (e.g. 5m)", id="logs-since")
        self._filter = Input(placeholder="filter logs", id="logs-filter")
        self._detail = Static("(no log selected)", id="logs-detail-content", markup=False)
        self._detail_panel = Vertical(self._detail, id="logs-detail-panel")

    @override
    def compose(self) -> ComposeResult:
        yield from self.compose_header()
        yield Horizontal(self._since, self._filter, id="logs-controls")
        with Horizontal(id="logs-body"):
            yield self._log_view
            yield self._detail_panel
        yield Footer()

    def on_mount(self) -> None:
        self._update_border_title()
        self._detail_panel.border_title = "Log detail"
        self._detail_panel.display = False
        self.update_breadcrumb([("logs", "breadcrumb"), (self._target(), "breadcrumb-active")])
        self._refresh_status()
        self._log_view.focus()
        self.set_interval(_FLUSH_SECONDS, self.flush_stream)
        self.reload()

    def on_unmount(self) -> None:
        self.workers.cancel_group(self, "logs-load")
        self._stop_streaming()

    def on_key(self, event: Key) -> None:
        if event.key != "escape":
            return
        event.stop()
        if self._log_view.has_focus:
            self.app.pop_screen()
        else:
            self._log_view.focus()

    @work(exclusive=True, group="logs-load")
    async def reload(self) -> None:
        self._stop_streaming()
        self._pending_stream_lines.clear()
        self._log_view.clear()
        self._refresh_status()
        try:
            since_seconds = parse_since_duration(self.since_text)
        except ValueError as error:
            self._log_view.append_batch([f"error: {error}"])
            self.selected_visible_index = 0
            self._refresh_status()
            self._refresh_detail()
            return
        async with self.kuno_app.client(self.context) as client:
            groups = await asyncio.gather(
                *(self._read_pod(client, pod, since_seconds) for pod in self._pods())
            )
        self._log_view.append_batch([line for group in groups for line in group])
        if self.follow_enabled or self._store.visible_count == 0:
            self.selected_visible_index = max(self._store.visible_count - 1, 0)
            self._refresh_status()
            self._refresh_detail()
            if self.follow_enabled and not self.previous_enabled:
                self._start_streaming()
        else:
            self._select(min(self.selected_visible_index, self._store.visible_count - 1))

    async def _read_pod(self, client: KubeClient, pod: str, since_seconds: int | None) -> list[str]:
        prefix = self._prefix(pod)
        try:
            text = await read_pod_logs(
                client,
                self.namespace,
                pod,
                container_name=self.container_name,
                tail_lines=self.kuno_config.tail_lines,
                since_seconds=since_seconds,
                timestamps=self.timestamps_enabled,
                previous=self.previous_enabled,
            )
        except KubeApiError as error:
            return [f"{prefix}error: {error}"]
        return [f"{prefix}{line}" for line in text.splitlines()]

    async def _stream(self, pod: str) -> None:
        prefix = self._prefix(pod)
        try:
            async with self.kuno_app.client(self.context) as client:
                async for line in stream_pod_logs(
                    client,
                    self.namespace,
                    pod,
                    container_name=self.container_name,
                    tail_lines=0,
                    timestamps=self.timestamps_enabled,
                ):
                    self._pending_stream_lines.append(f"{prefix}{line}")
        except KubeApiError as error:
            self._pending_stream_lines.append(f"{prefix}error: {error}")

    def flush_stream(self) -> None:
        """Drain the stream buffer into the log view once per timer tick."""
        if not self._pending_stream_lines:
            return
        batch = list(self._pending_stream_lines)
        self._pending_stream_lines.clear()
        self._log_view.append_batch(batch)
        if self.follow_enabled:
            self.selected_visible_index = max(self._store.visible_count - 1, 0)
        self._refresh_status()

    def on_click(self, event: Click) -> None:
        selection = self._log_view.text_selection
        if selection is not None and selection.start != selection.end:
            return
        offset = event.get_content_offset(self._log_view)
        if offset is None:
            return
        index = self._log_view.visible_index_at_visual_row(
            self._log_view.scroll_offset.y + offset.y
        )
        if index is not None:
            self._select(index, scroll=False)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input is self._filter:
            self._log_view.set_filter(event.value)
            self.selected_visible_index = max(self._store.visible_count - 1, 0)
            self._refresh_status()
            self._refresh_detail()
        elif event.input is self._since:
            self.since_text = event.value

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input is self._since:
            self.reload()
        self._log_view.focus()

    def action_focus_input(self, field: str) -> None:
        (self._filter if field == "filter" else self._since).focus()

    def action_clear_filter(self) -> None:
        self._filter.value = ""

    def on_log_view_user_scrolled_up(self, _message: LogView.UserScrolledUp) -> None:
        if self.follow_enabled:
            self.follow_enabled = False
            self._stop_streaming()
            self._refresh_status()

    def action_toggle_follow(self) -> None:
        self.follow_enabled = not self.follow_enabled
        self._log_view.follow_mode = self.follow_enabled
        if self.follow_enabled:
            if self.previous_enabled:
                self.previous_enabled = False
                self._update_border_title()
                self.reload()
                return
            self._log_view.select_seq(None)
            self._log_view.scroll_end(animate=False, immediate=False, x_axis=False)
            self._start_streaming()
        else:
            self._stop_streaming()
        self._refresh_status()

    def action_toggle_previous(self) -> None:
        self.previous_enabled = not self.previous_enabled
        if self.previous_enabled:
            self.follow_enabled = False
            self._log_view.follow_mode = False
            self._stop_streaming()
        self._update_border_title()
        self.reload()

    def action_toggle_detail(self) -> None:
        self.details_visible = not self.details_visible
        self._detail_panel.display = self.details_visible
        self._refresh_detail()

    def action_select(self, step: int) -> None:
        self._select(self.selected_visible_index + step)

    def action_page(self, direction: int) -> None:
        step = max(self._log_view.scrollable_content_region.height - 2, 1)
        self._select(self.selected_visible_index + direction * step)

    def action_scroll_x(self, delta: int) -> None:
        self._log_view.scroll_relative(x=delta, animate=False)

    def action_jump(self, edge: str) -> None:
        self._select(0 if edge == "top" else self._store.visible_count - 1)

    def action_cycle_mode(self) -> None:
        self.mode = LogMode.RAW if self.mode is LogMode.STRUCTURED else LogMode.STRUCTURED
        self.kuno_config.log_mode = self.mode
        self._log_view.set_mode(self.mode)
        self._persist()
        self._refresh_status()
        self._refresh_detail()

    def action_toggle_wrap(self) -> None:
        self.wrap_enabled = not self.wrap_enabled
        self.kuno_config.wrap_logs = self.wrap_enabled
        self._log_view.set_wrap(wrap=self.wrap_enabled)
        self._persist()
        self._refresh_status()

    def action_toggle_timestamps(self) -> None:
        self.timestamps_enabled = not self.timestamps_enabled
        self.kuno_config.timestamps_enabled = self.timestamps_enabled
        self._persist()
        self.reload()

    def action_copy(self, kind: str) -> None:
        self._copy(rendered=kind == "rendered")

    def action_container(self, step: int) -> None:
        if isinstance(self.logs_source, PodSource):
            containers = tuple(
                dict.fromkeys(
                    (
                        *self.logs_source.all_containers,
                        *self.logs_source.init_containers,
                        *self.logs_source.ephemeral_containers,
                    )
                )
            )
            self.container_name = _cycle(containers, self.container_name, step)
            self._update_border_title()
            self.update_breadcrumb([("logs", "breadcrumb"), (self._target(), "breadcrumb-active")])
            self.reload()

    def action_replica(self, step: int) -> None:
        self.focused_pod = _cycle(self._replicas(), self.focused_pod, step)
        self.reload()

    def action_all_replicas(self) -> None:
        self.focused_pod = None
        self.reload()

    def action_reload(self) -> None:
        self.reload()

    def action_back(self) -> None:
        self._stop_streaming()
        self.app.pop_screen()

    def _select(self, index: int, *, scroll: bool = True) -> None:
        if self._store.visible_count <= 0:
            return
        self.follow_enabled = False
        self._log_view.follow_mode = False
        self._stop_streaming()
        self.selected_visible_index = min(max(index, 0), self._store.visible_count - 1)
        seq = self._store.visible_item(self.selected_visible_index)[0]
        self._log_view.select_seq(seq)
        row = self._log_view.row_for_seq(seq)
        if scroll and row is not None:
            self._log_view.ensure_row_visible(row, self._log_view.row_height_for_seq(seq))
        self._refresh_detail()
        self._refresh_status()

    def _copy(self, *, rendered: bool) -> None:
        text = self._selected_text(rendered=rendered)
        if text is None:
            self.notify("Nothing to copy", severity="warning")
            return
        self.app.copy_to_clipboard(text)
        self.notify(f"Copied {'rendered' if rendered else 'raw'} logs")

    def _selected_text(self, *, rendered: bool) -> str | None:
        selection = self._log_view.text_selection
        if selection is not None:
            selected = self._log_view.get_selected_text(selection, rendered=rendered)
            if selected is not None and selected != "":
                return selected
        if not 0 <= self.selected_visible_index < self._store.visible_count:
            return None
        parsed = self._store.visible_item(self.selected_visible_index)[1]
        return format_parsed_plain(parsed, self.mode) if rendered else parsed.raw

    def _refresh_detail(self) -> None:
        if not self.details_visible:
            return
        index = self.selected_visible_index
        if not 0 <= index < self._store.visible_count:
            self._detail_panel.border_title = "Log detail"
            self._detail.update("(no log selected)")
            return
        parsed = self._store.visible_item(index)[1]
        stamp = f"{parsed.timestamp}\n\n" if parsed.timestamp is not None else ""
        self._detail_panel.border_title = f"Log detail ({index + 1}/{self._store.visible_count})"
        self._detail.update(f"{stamp}{format_parsed_plain(parsed, LogMode.STRUCTURED)}")

    def _refresh_status(self) -> None:
        store = self._store
        count = (
            str(store.total_count)
            if store.visible_count == store.total_count
            else f"{store.visible_count}/{store.total_count}"
        )
        flags = "FOLLOW|" if self.follow_enabled else ""
        flags += "PREV|" if self.previous_enabled else ""
        flags += "WRAP|" if self.wrap_enabled else ""
        flags += "TS|" if self.timestamps_enabled else ""
        self.update_status(f"{count} [{flags}{self.mode.value.upper()}]")

    def _start_streaming(self) -> None:
        self._stop_streaming()
        self._stream_workers = [
            self.run_worker(self._stream(pod), group=_STREAM_GROUP, exclusive=False)
            for pod in self._pods()
        ]

    def _stop_streaming(self) -> None:
        for worker in self._stream_workers:
            worker.cancel()
        self._stream_workers = []

    def _pods(self) -> list[str]:
        if isinstance(self.logs_source, WorkloadSource):
            if self.focused_pod is not None:
                return [self.focused_pod]
            return list(self.logs_source.pod_names)
        return [self.logs_source.pod_name]

    def _replicas(self) -> list[str]:
        if isinstance(self.logs_source, WorkloadSource):
            return list(self.logs_source.pod_names)
        return []

    def _prefix(self, pod: str) -> str:
        return f"[{pod}] " if isinstance(self.logs_source, WorkloadSource) else ""

    def _update_border_title(self) -> None:
        suffix = " (previous)" if self.previous_enabled else ""
        self._log_view.border_title = f"Logs — {self._target()}{suffix}"

    def _target(self) -> str:
        source = self.logs_source
        if isinstance(source, WorkloadSource):
            return f"{source.workload_kind}/{source.name}"
        if self.container_name is not None:
            suffix = ""
            if self.container_name in source.init_containers:
                suffix = " (init)"
            elif self.container_name in source.ephemeral_containers:
                suffix = " (ephemeral)"
            return f"{source.pod_name}/{self.container_name}{suffix}"
        return source.pod_name

    def _persist(self) -> None:
        try:
            save_config(self.kuno_config)
        except OSError as error:
            self.notify(f"Could not save config: {error}", severity="warning")
