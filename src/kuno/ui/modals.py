"""Modal screens: confirm, config, about, shortcuts and the splash."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Footer, Input, Select, Static, Switch
from typing_extensions import override

from kuno.commands import active_command_descriptions
from kuno.config import DEFAULT_THEME, effective_hidden_namespaces, effective_read_only
from kuno.ext import get_registry
from kuno.models import ExplorerView, LogMode, ViewId
from kuno.ui.chrome import KunoScreen

if TYPE_CHECKING:
    from textual.app import ComposeResult
    from textual.binding import BindingType
    from textual.widget import Widget

    from kuno.config import KunoConfig

_VIEW_KEYS: dict[ExplorerView, str] = {
    ExplorerView.CONFIGMAPS: "Enter  Details  ·  x  Data\nd  Describe  ·  y  YAML",
    ExplorerView.CONTAINERS: "Enter  Open logs\nl  Logs  ·  d  Describe",
    ExplorerView.CONTEXTS: "Enter  Switch context",
    ExplorerView.CRDS: "Enter  Open resources\nd  Describe  ·  y  YAML",
    ExplorerView.NAMESPACES: "Enter  Switch namespace\nh  Show/hide hidden namespaces",
    ExplorerView.PODS: "Enter  Containers\nl  Logs  ·  d  Describe  ·  y  YAML",
    ExplorerView.DEPLOYMENTS: "Enter  Pods\nl  Logs  ·  d  Describe  ·  y  YAML",
    ExplorerView.STATEFULSETS: "Enter  Pods\nl  Logs  ·  d  Describe  ·  y  YAML",
    ExplorerView.SERVICES: "Enter  Pods\nd  Describe  ·  y  YAML",
    ExplorerView.PVC: "Enter  Details\nd  Describe  ·  y  YAML",
    ExplorerView.SECRETS: "Enter  Details  ·  x  Decode\nd  Describe  ·  y  YAML",
    ExplorerView.CRONJOBS: (
        "Enter  Jobs  ·  t  Trigger  ·  s  Suspend/Resume\nd  Describe  ·  y  YAML"
    ),
    ExplorerView.DAEMONSETS: (
        "Enter  Pods  ·  l  Logs  ·  ctrl+r  Restart\nd  Describe  ·  y  YAML"
    ),
    ExplorerView.JOBS: "Enter  Pods  ·  l  Logs\nd  Describe  ·  y  YAML",
    ExplorerView.REPLICASETS: "Enter  Pods\nd  Describe  ·  y  YAML",
    ExplorerView.NODES: "Enter  Pods\nd  Describe  ·  y  YAML",
    ExplorerView.INGRESSES: "Enter  Service\nd  Describe  ·  y  YAML",
    ExplorerView.HPA: "d  Describe  ·  y  YAML",
    ExplorerView.PV: "d  Describe  ·  y  YAML",
    ExplorerView.STORAGECLASSES: "d  Describe  ·  y  YAML",
    ExplorerView.ENDPOINTS: "d  Describe  ·  y  YAML",
    ExplorerView.PDB: "d  Describe  ·  y  YAML",
    ExplorerView.NETPOL: "d  Describe  ·  y  YAML",
    ExplorerView.SERVICEACCOUNTS: "d  Describe  ·  y  YAML",
    ExplorerView.ROLES: "d  Describe  ·  y  YAML",
    ExplorerView.CLUSTERROLES: "d  Describe  ·  y  YAML",
    ExplorerView.ROLEBINDINGS: "d  Describe  ·  y  YAML",
    ExplorerView.CLUSTERROLEBINDINGS: "d  Describe  ·  y  YAML",
}
_GLOBAL_KEYS = (
    "j / k  Move  ·  g / G  Top / bottom  ·  Enter  Open\n"
    "Backspace  Back  ·  r  Refresh  ·  i  Info  ·  ?  This guide\n"
    ":  Command palette  ·  /  Filter  ·  0  All NS  ·  Escape  Close"
)


def _row(label: str, widget: Widget) -> Horizontal:
    """One labelled config row."""
    return Horizontal(Static(label, classes="config-label"), widget, classes="config-row")


def _command_grid(per_line: int = 2) -> str:
    cells = [f"{name} {description}" for name, description in active_command_descriptions()]
    rows = [cells[start : start + per_line] for start in range(0, len(cells), per_line)]
    return "\n".join("  ·  ".join(row) for row in rows)


def _positive(text: str, fallback: int) -> int:
    try:
        value = int(text)
    except ValueError:
        return fallback
    return value if value > 0 else fallback


class ConfirmActionScreen(ModalScreen[bool]):
    """Yes/no dialog used before destructive actions."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
        ("n", "cancel", "No"),
        ("y", "confirm", "Yes"),
        ("left", "focus_button('no')", ""),
        ("h", "focus_button('no')", ""),
        ("up", "focus_button('no')", ""),
        ("right", "focus_button('yes')", ""),
        ("l", "focus_button('yes')", ""),
        ("down", "focus_button('yes')", ""),
    ]

    def __init__(self, title: str, message: str) -> None:
        super().__init__()
        self._title = title
        self._message = message
        self._no = Button("Cancel", id="confirm-no")
        self._yes = Button("Confirm", id="confirm-yes", variant="error")

    @override
    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-dialog"):
            yield Static(self._title, id="confirm-title", markup=False)
            yield Static(self._message, id="confirm-message", markup=False)
            with Horizontal(id="confirm-actions"):
                yield self._no
                yield self._yes

    def on_mount(self) -> None:
        self._no.focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button is self._yes)

    def action_cancel(self) -> None:
        self.dismiss(result=False)

    def action_confirm(self) -> None:
        self.dismiss(result=True)

    def action_focus_button(self, which: str) -> None:
        (self._no if which == "no" else self._yes).focus()


class ConfigScreen(KunoScreen[None]):
    """Edits the persisted kuno config, previewing the selected theme."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("s", "save", "Save"),
        ("ctrl+s", "save", "Save"),
        ("escape", "close", "Back"),
    ]

    def __init__(self, *, kuno_config: KunoConfig, app_themes: list[str]) -> None:
        super().__init__()
        self._config = kuno_config
        self._original_theme = kuno_config.theme
        themes = [theme for theme in app_themes if theme != "textual-ansi"]
        chosen = kuno_config.theme if kuno_config.theme in themes else Select.NULL
        options = [(name, name) for name in themes]
        self._theme = Select[str](options, value=chosen, id="config-theme")
        modes = [(mode.value, mode.value) for mode in LogMode]
        self._mode = Select[str](modes, value=kuno_config.log_mode.value, id="config-log-mode")
        self._tail = Input(type="integer", id="config-tail-lines")
        self._wrap = Switch(value=kuno_config.wrap_logs, id="config-wrap")
        self._timestamps = Switch(value=kuno_config.timestamps_enabled, id="config-timestamps")
        self._hidden = Static("", id="config-hidden-namespaces", markup=False)

    @override
    def compose(self) -> ComposeResult:
        yield from self.compose_header()
        with VerticalScroll(id="config-panel"):
            with Vertical(classes="config-section"):
                yield Static("UI", classes="panel-title")
                yield _row("Theme", self._theme)
            with Vertical(classes="config-section"):
                yield Static("Logs", classes="panel-title")
                yield _row("Default mode", self._mode)
                yield _row("Tail lines", self._tail)
                yield _row("Wrap lines", self._wrap)
                yield _row("Show timestamps", self._timestamps)
                yield self._hidden
        yield Footer()

    def on_mount(self) -> None:
        self._original_theme = self.app.theme
        startup = self.kuno_app.resolved_startup_config
        context = None if startup is None else startup.context
        hidden = effective_hidden_namespaces(self._config, context)
        summary = f"Hidden namespaces: {', '.join(hidden)}" if hidden else "No hidden namespaces"
        if effective_read_only(
            self._config, context, cli_read_only=self.kuno_app.startup_config.read_only
        ):
            summary = f"{summary} (read-only)"
        self._hidden.update(summary)
        self._tail.value = str(self._config.tail_lines)
        self.update_status()
        self.update_breadcrumb([("config", "breadcrumb-active")])
        self._theme.focus()

    def on_select_changed(self, event: Select.Changed) -> None:
        """Preview the theme on the running app; nothing is written before Save."""
        if event.select is self._theme and isinstance(event.value, str):
            self.app.theme = event.value

    def action_save(self) -> None:
        theme = self._theme.value
        mode = self._mode.value
        self._config.theme = theme if isinstance(theme, str) else self._config.theme
        self._config.log_mode = LogMode(mode) if isinstance(mode, str) else self._config.log_mode
        self._config.tail_lines = _positive(self._tail.value, self._config.tail_lines)
        self._config.wrap_logs = self._wrap.value
        self._config.timestamps_enabled = self._timestamps.value
        self.kuno_app.set_theme(self._config.theme)
        self.notify("Config saved")
        self.app.pop_screen()

    def action_close(self) -> None:
        """Leave without saving, putting the previous theme back on screen."""
        previous = self._original_theme
        self.app.theme = previous if previous in self.app.available_themes else DEFAULT_THEME
        self.app.pop_screen()


class AboutScreen(ModalScreen[None]):
    """Tiny about panel."""

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "close", "Close"), ("q", "close", "Close")]

    @override
    def compose(self) -> ComposeResult:
        yield Static(
            "kuno\n\nA Kubernetes TUI focused on fast operational workflows and better logs.\n\n"
            "Press Escape to close.",
            id="about-panel",
            markup=False,
        )

    def action_close(self) -> None:
        self.dismiss(None)


class ShortcutScreen(ModalScreen[None]):
    """Keyboard reference for the active view."""

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "close", "Close"), ("q", "close", "Close")]

    def __init__(self, current_view: ViewId, screen_name: str | None = None) -> None:
        super().__init__()
        self._view = current_view
        self._screen = screen_name

    @override
    def compose(self) -> ComposeResult:
        with Vertical(id="shortcuts-screen"), VerticalScroll(id="shortcuts-panel"):
            yield Static("SHORTCUTS", id="shortcuts-title")
            yield Static(_GLOBAL_KEYS, id="shortcuts-keys", markup=False)
            yield Static(self._view_keys(), id="shortcuts-view", markup=False)
            yield Static(_command_grid(), id="shortcuts-commands", markup=False)

    def _view_keys(self) -> str:
        screen = "" if self._screen is None else f" · {self._screen.upper()}"
        if isinstance(self._view, ExplorerView):
            return f"{self._view.value.upper()}{screen}\n{_VIEW_KEYS[self._view]}"
        extra = get_registry().get_view(self._view)
        if extra is None:
            return f"{self._view.upper()}{screen}\nEnter  Details"
        hints: list[str] = [f"{action.key}  {action.label}" for action in extra.actions]
        used_keys = {action.key for action in extra.actions}
        for cap, key, label in (
            ("logs", "l", "Logs"),
            ("describe", "d", "Describe"),
            ("yaml", "y", "YAML"),
        ):
            if cap in extra.capabilities and key not in used_keys:
                hints.append(f"{key}  {label}")
        body = "  ·  ".join(hints) if hints else "Enter  Details"
        return f"{extra.title.upper()}{screen}\n{body}"

    def action_close(self) -> None:
        self.dismiss(None)


class SplashScreen(Screen[None]):
    """Startup splash that dismisses as soon as the app is ready.

    The app may become ready before this screen is mounted, so ``mark_ready``
    only records the fact and lets ``on_mount`` do the dismissing.
    """

    def __init__(self, logo: str) -> None:
        super().__init__()
        self._logo = logo
        self._ready = False

    @override
    def compose(self) -> ComposeResult:
        yield Static(self._logo, id="splash-logo", markup=False)

    def on_mount(self) -> None:
        if self._ready:
            self.dismiss(None)

    def mark_ready(self) -> None:
        self._ready = True
        if self.is_attached:
            self.dismiss(None)
