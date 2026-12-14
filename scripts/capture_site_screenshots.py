"""Capture isolated, fixture-backed Kuno screens for the project landing page."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

from textual.widgets import Static

from kuno.app import KunoApp
from kuno.config import KunoConfig
from kuno.k8s.resources import ListResult
from kuno.models import EventSummary, PodRow, PodSource, StartupConfig
from kuno.ui.chrome import KunoScreen
from kuno.ui.log_view import LogView
from kuno.ui.logs_screen import LogsScreen
from kuno.ui.viewer import EventsScreen, ManifestScreen

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from kuno.ui.explorer import ExplorerScreen

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "site" / "assets" / "screens"
THEME_OUTPUT = ROOT / "site" / "assets" / "themes.json"
THEME_NAMES = ("nord", "dracula", "catppuccin-latte", "solarized-light")
FIXED_STATUS = "\u2b22 kuno \u2502 ctx: demo-cluster \u2502 ns: storefront \u2502 09:41"
MIB = 1024 * 1024

# Ages are fixed numbers of seconds, never wall-clock deltas, so every rerun
# redraws the same table.
PODS = [
    PodRow("storefront-7d9f", 1, 1, "Running", 0, 720, ("web",), cpu_use_m=24, mem_use_b=48 * MIB),
    PodRow("catalog-55bd", 1, 1, "Running", 0, 1080, ("api",), cpu_use_m=31, mem_use_b=72 * MIB),
    PodRow("checkout-2a10", 1, 1, "Running", 1, 1440, ("api",), cpu_use_m=42, mem_use_b=96 * MIB),
    PodRow("worker-6f83", 1, 1, "Running", 0, 1860, ("jobs",), cpu_use_m=18, mem_use_b=40 * MIB),
]

LOGS = """2026-11-19T14:31:02Z {"level":"info","logger":"catalog","message":"cache hit","ttl":60}
[web] 2026-11-19T14:31:03Z {"level":"warning","msg":"slow upstream","duration_ms":812}
2026-11-19T14:31:05Z INFO  health check passed
2026-11-19T14:31:08Z {"level":"error","logger":"checkout","message":"payment declined"}
2026-11-19T14:31:11Z {"level":"debug","component":"pool","message":"connection ready"}
"""

MANIFEST = """apiVersion: v1
kind: Pod
metadata:
  name: storefront-7d9f
  namespace: storefront
  labels:
    app: storefront
    tier: frontend
spec:
  containers:
    - name: web
      image: example.invalid/storefront:1.4.2
      ports:
        - containerPort: 8080
status:
  phase: Running
"""

EVENTS = [
    EventSummary(
        "evt-1",
        "Normal",
        "Scheduled",
        "Successfully assigned storefront/storefront-7d9f to node-a",
        120,
        "Pod",
        "storefront-7d9f",
        1,
    ),
    EventSummary(
        "evt-2",
        "Normal",
        "Pulled",
        "Container image already present on machine",
        120,
        "Pod",
        "storefront-7d9f",
        1,
    ),
    EventSummary(
        "evt-3", "Normal", "Started", "Started container web", 120, "Pod", "storefront-7d9f", 1
    ),
    EventSummary(
        "evt-4",
        "Warning",
        "BackOff",
        "Back-off restarting failed container api",
        480,
        "Pod",
        "checkout-2a10",
        2,
    ),
]


class FakeClient:
    """Stand-in for KubeClient so no fixture screen ever reaches a cluster."""

    metrics_unavailable_until = 0.0

    def __init__(
        self, context: str, config_file: str | None = None, *, reusable: bool = False
    ) -> None:
        self.context = context
        self.config_file = config_file
        self.reusable = reusable

    async def connect(self) -> None:
        return None

    async def invalidate(self) -> None:
        return None

    async def close(self, **_kwargs: object) -> None:
        return None

    async def get_json(self, _path: str, **_kwargs: object) -> dict[str, object]:
        return {}

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


async def fake_list_resources(*_args: object, **_kwargs: object) -> ListResult[PodRow]:
    return ListResult(items=PODS, resource_version="")


async def fake_list_namespaces(*_args: object, **_kwargs: object) -> list[str]:
    return ["storefront"]


async def fake_read_pod_logs(*_args: object, **_kwargs: object) -> str:
    return LOGS


async def fake_stream_pod_logs(*_args: object, **_kwargs: object) -> AsyncIterator[str]:
    """The follow stream starts at tail 0, so the fixture has no new lines to add."""
    for line in ():  # pragma: no cover - empty async generator
        yield line


def _pin_status(screen: KunoScreen[object], extra: str = "") -> None:
    """Rewrite the header without the wall clock, keeping any screen-specific text."""
    text = FIXED_STATUS if not extra else f"{FIXED_STATUS} \u2502 {extra}"
    screen.query_one("#status-line", Static).update(text)


def save_screenshot(app: KunoApp, path: Path) -> None:
    app.save_screenshot(path)
    svg = path.read_text(encoding="utf-8")
    path.write_text(re.sub(r"terminal-\d+", "terminal-kuno", svg), encoding="utf-8")


def patches() -> ExitStack:
    stack = ExitStack()
    stack.enter_context(
        patch("kuno.app.load_available_context_names", return_value=["demo-cluster"])
    )
    stack.enter_context(
        patch("kuno.app.resolve_startup_targets", side_effect=lambda _config: _config)
    )
    stack.enter_context(patch("kuno.app.KubeClient", FakeClient))
    stack.enter_context(patch("kuno.app.save_config", lambda _config: None))
    stack.enter_context(patch("kuno.ui.explorer.list_resources", new=fake_list_resources))
    stack.enter_context(patch("kuno.ui.explorer.list_namespaces", new=fake_list_namespaces))
    stack.enter_context(patch("kuno.ui.logs_screen.read_pod_logs", new=fake_read_pod_logs))
    stack.enter_context(patch("kuno.ui.logs_screen.stream_pod_logs", new=fake_stream_pod_logs))
    # The header prints the wall clock; pin both the formatter and every screen's
    # update hook so reruns are byte-identical.
    stack.enter_context(patch("kuno.ui.chrome.format_status_text", lambda _app: FIXED_STATUS))
    stack.enter_context(patch.object(KunoScreen, "update_status", _pin_status))
    return stack


def demo_app(theme_name: str) -> KunoApp:
    config = KunoConfig(path=ROOT / "site" / ".demo-config.toml", theme=theme_name)
    return KunoApp(
        StartupConfig(context="demo-cluster", namespace="storefront"), config, show_splash=False
    )


async def capture_theme_demos() -> None:
    themes = {}
    for theme_name in THEME_NAMES:
        app = demo_app(theme_name)
        with patches():
            async with app.run_test(size=(118, 36)) as pilot:
                await pilot.pause(0.2)
                save_screenshot(app, OUTPUT / f"pods-{theme_name}.svg")
                theme = app.get_theme(theme_name)
                themes[theme_name] = {
                    key: value
                    for key, value in vars(theme).items()
                    if key
                    in {
                        "name",
                        "primary",
                        "secondary",
                        "accent",
                        "foreground",
                        "background",
                        "surface",
                        "panel",
                        "success",
                        "warning",
                        "error",
                        "dark",
                        "variables",
                    }
                }
    THEME_OUTPUT.write_text(json.dumps(themes, indent=2) + "\n", encoding="utf-8")


async def capture() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    config = KunoConfig(path=ROOT / "site" / ".demo-config.toml", theme="nord")
    app = KunoApp(
        StartupConfig(context="demo-cluster", namespace="storefront"), config, show_splash=False
    )

    with patches():
        async with app.run_test(size=(118, 36)) as pilot:
            await pilot.pause(0.2)
            explorer = cast("ExplorerScreen", app.screen)
            save_screenshot(app, OUTPUT / "pods.svg")

            explorer.action_toggle_info()
            await pilot.pause()
            save_screenshot(app, OUTPUT / "pod-details.svg")

            app.push_screen(
                ManifestScreen(yaml_content=MANIFEST, resource_name="pod/storefront-7d9f")
            )
            await pilot.pause(0.5)
            save_screenshot(app, OUTPUT / "manifest.svg")
            await pilot.press("escape")
            await pilot.pause()

            app.push_screen(EventsScreen(events=EVENTS, title="Events \u2014 storefront"))
            await pilot.pause(0.5)
            save_screenshot(app, OUTPUT / "events.svg")
            await pilot.press("escape")
            await pilot.pause()

            logs = LogsScreen(
                context="demo-cluster",
                namespace="storefront",
                logs_source=PodSource(pod_name="storefront-7d9f", container_name="web"),
                kuno_config=config,
            )
            app.push_screen(logs)
            await pilot.pause(0.3)
            # Park both captures at the top of the buffer so the site can crop raw and pretty
            # to the same rows; following would scroll wrapped JSON out of frame.
            logs.query_one("#logs-output", LogView).scroll_home(animate=False)
            await pilot.pause(0.2)
            save_screenshot(app, OUTPUT / "logs-raw.svg")
            logs.action_cycle_mode()
            await pilot.pause(0.3)
            logs.query_one("#logs-output", LogView).scroll_home(animate=False)
            await pilot.pause(0.2)
            save_screenshot(app, OUTPUT / "logs-pretty.svg")

    await capture_theme_demos()


if __name__ == "__main__":
    asyncio.run(capture())
