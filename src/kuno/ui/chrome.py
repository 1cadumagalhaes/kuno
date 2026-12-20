"""Chrome shared by every screen: header line, breadcrumb, and app protocol."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar, cast

from rich.text import Text
from textual.color import Color, ColorParseError
from textual.screen import Screen
from textual.widgets import Static

from kuno.system_theme import luminance

if TYPE_CHECKING:
    from collections.abc import Sequence

    from textual.app import ComposeResult
    from textual.theme import Theme

    from kuno.config import KunoConfig
    from kuno.k8s.client import KubeClient
    from kuno.k8s.kubectl import PortForwardManager
    from kuno.models import StartupConfig
    from kuno.state import KunoState

ResultT = TypeVar("ResultT")


class KunoAppProtocol(Protocol):
    """The subset of the app that screens rely on."""

    startup_config: StartupConfig
    resolved_startup_config: StartupConfig | None
    kuno_config: KunoConfig
    state: KunoState
    available_contexts: list[str]
    available_namespaces: list[str]
    port_forwards: PortForwardManager

    def client(self, context: str) -> KubeClient: ...

    async def invalidate_client(self, context: str) -> None: ...

    def set_theme(self, theme_name: str) -> None: ...

    def dismiss_splash(self) -> None: ...

    def is_read_only(self, context: str | None = None) -> bool: ...


def format_status_text(app: KunoAppProtocol) -> str:
    """Build the clock/context/namespace status line."""
    resolved = app.resolved_startup_config
    startup_config = app.startup_config if resolved is None else resolved
    context = startup_config.context or "auto"
    namespace = "all" if startup_config.all_namespaces else (startup_config.namespace or "auto")
    now = datetime.now().astimezone().strftime("%H:%M")
    badge = "\u2b22 kuno [RO]" if app.is_read_only() else "\u2b22 kuno"
    pf_segment = (
        f" \u2502 pf: {pf_count}" if (pf_count := app.port_forwards.active_count()) > 0 else ""
    )
    return f"{badge} \u2502 ctx: {context} \u2502 ns: {namespace}{pf_segment} \u2502 {now}"


class KunoScreen(Screen[ResultT], Generic[ResultT]):
    """Base screen providing the shared header helpers."""

    @property
    def kuno_app(self) -> KunoAppProtocol:
        """The running app, seen through the screen-facing protocol."""
        return cast("KunoAppProtocol", self.app)

    _breadcrumb_parts: tuple[tuple[str, str], ...] = ()
    _breadcrumb_theme_subscribed: bool = False

    def compose_header(self) -> ComposeResult:
        """Yield the status line and breadcrumb widgets."""
        yield Static("", id="status-line", markup=False)
        yield Static("", id="breadcrumb")

    def update_status(self, extra: str = "") -> None:
        """Refresh the status line, optionally appending screen-specific state."""
        text = format_status_text(self.kuno_app)
        if extra:
            text = f"{text} \u2502 {extra}"
        self.query_one("#status-line", Static).update(text)

    def update_breadcrumb(self, parts: Sequence[tuple[str, str]]) -> None:
        """Refresh the breadcrumb from (label, color-or-theme-var) pairs."""
        self._breadcrumb_parts = tuple(parts)
        if not self._breadcrumb_theme_subscribed and self.is_running:
            self._breadcrumb_theme_subscribed = True
            self.app.theme_changed_signal.subscribe(self, self._on_breadcrumb_theme_changed)
        theme = self.app.get_theme(self.app.theme)
        variables = theme.variables if theme is not None else {}
        fallbacks = (
            {}
            if theme is None
            else {
                "breadcrumb": theme.primary,
                "breadcrumb-active": theme.accent or theme.secondary or theme.primary,
                "primary": theme.primary,
                "secondary": theme.secondary or theme.primary,
                "accent": theme.accent or theme.primary,
                "surface": theme.surface or theme.primary,
                "error": theme.error or "#ff0000",
                "success": theme.success or "#00ff00",
                "warning": theme.warning or "#ffff00",
            }
        )
        text = Text()
        for index, (label, color) in enumerate(parts):
            if index > 0:
                text.append(" > ", style="dim")
            resolved = variables.get(color) or fallbacks.get(color, color)
            bg_hex = _hex_color(resolved)
            text.append(f" {label} ", style=f"bold {_contrast_fg(bg_hex)} on {bg_hex}")
        self.query_one("#breadcrumb", Static).update(text)

    def _on_breadcrumb_theme_changed(self, _theme: Theme) -> None:
        if self.is_mounted and self._breadcrumb_parts:
            self.update_breadcrumb(self._breadcrumb_parts)


def _hex_color(value: str) -> str:
    try:
        return Color.parse(value).hex6
    except ColorParseError:
        return "#888888"


def _contrast_fg(bg_hex: str) -> str:
    color = Color.parse(bg_hex)
    return "#111111" if luminance((color.r, color.g, color.b)) > 0.179 else "#ffffff"
