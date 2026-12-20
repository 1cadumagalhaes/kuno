"""kuno's Textual application shell: lifecycle, theme, kube clients and palette."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, cast

from textual.app import App, SystemCommand
from textual.screen import ModalScreen
from typing_extensions import override

from kuno.commands import active_command_specs
from kuno.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_THEME,
    KunoConfig,
    effective_read_only,
    save_config,
)
from kuno.ext import load_extras
from kuno.k8s.client import KubeClient
from kuno.k8s.kubeconfig import (
    UnknownContextError,
    load_available_context_names,
    resolve_startup_targets,
)
from kuno.k8s.kubectl import PortForwardManager
from kuno.state import KunoState
from kuno.system_theme import build_system_theme
from kuno.ui.explorer import ExplorerScreen, ExplorerTable
from kuno.ui.logs_screen import LogsScreen
from kuno.ui.modals import (
    AboutScreen,
    ConfigScreen,
    ConfirmActionScreen,
    ContainerPickerScreen,
    PortForwardScreen,
    ShortcutScreen,
    SplashScreen,
)
from kuno.ui.overview_screen import OverviewScreen
from kuno.ui.viewer import DescribeScreen, EventsScreen, ManifestScreen

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from textual.screen import Screen

    from kuno.models import StartupConfig
    from kuno.system_theme import Palette

__all__ = [
    "SPLASH_LOGO",
    "AboutScreen",
    "ConfigScreen",
    "ConfirmActionScreen",
    "ContainerPickerScreen",
    "DescribeScreen",
    "EventsScreen",
    "ExplorerScreen",
    "ExplorerTable",
    "KunoApp",
    "LogsScreen",
    "ManifestScreen",
    "OverviewScreen",
    "PortForwardScreen",
    "ShortcutScreen",
    "SplashScreen",
]

SPLASH_LOGO = r"""
██╗  ██╗██╗   ██╗███╗   ██╗ ██████╗
██║ ██╔╝██║   ██║████╗  ██║██╔═══██╗
█████╔╝ ██║   ██║██╔██╗ ██║██║   ██║
██╔═██╗ ██║   ██║██║╚██╗██║██║   ██║
██║  ██╗╚██████╔╝██║ ╚████║╚██████╔╝
╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═══╝ ╚═════╝
"""


class KunoApp(App[None]):
    """Own the app lifecycle, the theme, the pooled clients and the palette."""

    CSS_PATH = "app.tcss"

    def __init__(
        self,
        startup_config: StartupConfig,
        kuno_config: KunoConfig | None = None,
        terminal_palette: Palette | None = None,
        *,
        show_splash: bool = True,
    ) -> None:
        super().__init__()
        self.startup_config = startup_config
        self.kuno_config = (
            kuno_config if kuno_config is not None else KunoConfig(path=DEFAULT_CONFIG_PATH)
        )
        self.state = KunoState()
        self.resolved_startup_config: StartupConfig | None = None
        self.available_contexts: list[str] = []
        self.available_namespaces: list[str] = []
        self.port_forwards = PortForwardManager()
        self.debug_enabled = False
        self._terminal_palette = terminal_palette
        self._show_splash = show_splash
        self._splash: SplashScreen | None = None
        self._clients: dict[str, KubeClient] = {}

    def on_mount(self) -> None:
        """Register the system theme, load extras, resolve the target, then mount screens."""
        self.register_theme(build_system_theme(self._terminal_palette))
        self.theme = self._known_theme(self.kuno_config.theme)
        load_extras()
        targets_resolved = self._resolve_targets()
        self.push_screen(ExplorerScreen())
        if self._show_splash and targets_resolved:
            self._splash = SplashScreen(SPLASH_LOGO)
            self.push_screen(self._splash)

    def _known_theme(self, theme_name: str) -> str:
        """The theme to apply for ``theme_name``, never an unregistered one."""
        normalized = _normalized_theme(theme_name)
        return normalized if normalized in self.available_themes else DEFAULT_THEME

    def _resolve_targets(self) -> bool:
        """Load the reachable contexts and the startup target, reporting failures."""
        try:
            kubeconfig = self.startup_config.kubeconfig
            self.available_contexts = load_available_context_names(kubeconfig)
            resolved = resolve_startup_targets(self.startup_config, kubeconfig)
            self.resolved_startup_config = replace(
                resolved,
                all_namespaces=self.startup_config.all_namespaces,
                read_only=self.startup_config.read_only,
                kubeconfig=kubeconfig,
                initial_view=self.startup_config.initial_view,
            )
        except UnknownContextError as error:
            self.notify(str(error), severity="error", timeout=10)
            return False
        return True

    def is_read_only(self, context: str | None = None) -> bool:
        """Return whether ``context`` (or the active target context) is read-only."""
        active = self.resolved_startup_config or self.startup_config
        target_context = active.context if context is None else context
        return effective_read_only(
            self.kuno_config, target_context, cli_read_only=self.startup_config.read_only
        )

    def client(self, context: str) -> KubeClient:
        """Return the pooled client for ``context``, connecting it on first use."""
        if context not in self._clients:
            self._clients[context] = KubeClient(
                context, self.startup_config.kubeconfig, reusable=True
            )
        return self._clients[context]

    async def invalidate_client(self, context: str) -> None:
        """Drop the pooled client for ``context`` so the next call reconnects."""
        pooled = self._clients.pop(context, None)
        if pooled is not None:
            await pooled.invalidate()

    async def on_unmount(self) -> None:
        """Stop active port-forwards and close every pooled client."""
        await self.port_forwards.stop_all()
        clients = list(self._clients.values())
        self._clients.clear()
        for pooled in clients:
            await pooled.close(force=True)

    @property
    @override
    def _background_screens(self) -> list[Screen[object]]:
        """Composite covered screens behind modals only, never behind full screens."""
        if not isinstance(self.screen, ModalScreen):
            return []
        screens = cast("list[Screen[object]]", super()._background_screens)
        for index in range(len(screens) - 1, -1, -1):
            if not isinstance(screens[index], ModalScreen):
                return screens[index:]
        return screens

    def set_theme(self, theme_name: str) -> None:
        """Apply ``theme_name`` and persist it so the next launch starts with it."""
        normalized = _normalized_theme(theme_name)
        if normalized not in self.available_themes:
            self.notify(f"Unknown theme: {theme_name}", severity="error")
            return
        self.theme = normalized
        self.kuno_config.theme = normalized
        try:
            save_config(self.kuno_config)
        except OSError as error:
            self.notify(f"Could not save the theme: {error}", severity="warning")

    def dismiss_splash(self) -> None:
        """Let the splash fade out once the first screen has data to show."""
        splash, self._splash = self._splash, None
        if splash is not None:
            splash.mark_ready()

    def run_command(self, raw: str) -> None:
        """Run a palette command on the explorer screen, which owns every command."""
        for screen in reversed(self.screen_stack):
            if isinstance(screen, ExplorerScreen):
                screen.execute_command(raw)
                return
        self.notify("The explorer is not ready yet", severity="warning")

    @override
    def get_system_commands(self, screen: Screen[object]) -> Iterable[SystemCommand]:
        """Build the palette from active command specs plus context/namespace switches."""
        yield from (
            SystemCommand(f":{spec.name}", spec.description, partial(self.run_command, spec.name))
            for spec in active_command_specs()
            if spec.argument == "none"
        )
        yield from self._switches("ctx", "context", self.available_contexts)
        yield from self._switches("ns", "namespace", self.available_namespaces)
        yield SystemCommand("Quit", "Quit the application", self.action_quit)

    def _switches(self, keyword: str, label: str, names: Sequence[str]) -> Iterable[SystemCommand]:
        """Palette entries that run ``:<keyword> <name>`` for each available name."""
        return (
            SystemCommand(
                f"Use {label} {name}",
                f"Switch to the {name} {label}",
                partial(self.run_command, f"{keyword} {name}"),
                discover=False,
            )
            for name in names
        )


def _normalized_theme(theme_name: str) -> str:
    """Map the retired ``textual-ansi`` name onto the generated system theme."""
    return "system" if theme_name == "textual-ansi" else theme_name
