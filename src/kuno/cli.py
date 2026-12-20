"""Command-line entry point: argument parsing, debug logging and app startup."""

from __future__ import annotations

import argparse
import logging
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from typing import TYPE_CHECKING

from kuno.config import KunoConfig, load_config, merge_startup_config
from kuno.models import StartupConfig

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kuno.system_theme import Palette

DEBUG_LOG_PATH = Path("/tmp/kuno_debug.log")  # noqa: S108
LOGGER_NAME = "kuno"
SYSTEM_THEMES = frozenset({"system", "textual-ansi"})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kuno", description="A terminal UI for Kubernetes.")
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {_get_version()}",
    )
    parser.add_argument(
        "-c",
        "--ctx",
        "--context",
        dest="contexts",
        action="append",
        metavar="CONTEXT",
        help="Kubernetes context to use",
    )
    parser.add_argument(
        "-n",
        "--ns",
        "--namespace",
        dest="namespaces",
        action="append",
        metavar="NAMESPACE",
        help="Kubernetes namespace to use",
    )
    parser.add_argument(
        "-A",
        "--all-namespaces",
        dest="all_namespaces",
        action="store_true",
        help="List resources across all namespaces",
    )
    parser.add_argument(
        "--readonly",
        "--read-only",
        dest="read_only",
        action="store_true",
        help="Disable mutating actions",
    )
    parser.add_argument(
        "--kubeconfig",
        dest="kubeconfigs",
        action="append",
        metavar="PATH",
        help="Path to the kubeconfig file to use",
    )
    parser.add_argument(
        "--view",
        dest="views",
        action="append",
        metavar="VIEW",
        help="Initial view to open (e.g. pods, deploy, nodes, overview)",
    )
    parser.add_argument(
        "-d",
        "--debug",
        action="store_true",
        help=f"Write debug output to {DEBUG_LOG_PATH}",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> tuple[StartupConfig, bool]:
    parser = build_parser()
    parsed = parser.parse_args(argv)
    context = _unique_value(parser, _option(parsed, "contexts"), "context")
    namespace = _unique_value(parser, _option(parsed, "namespaces"), "namespace")
    kubeconfig = _unique_value(parser, _option(parsed, "kubeconfigs"), "kubeconfig")
    initial_view = _unique_value(parser, _option(parsed, "views"), "view")
    all_namespaces = _option(parsed, "all_namespaces") is True
    read_only = _option(parsed, "read_only") is True
    debug = _option(parsed, "debug")
    return (
        StartupConfig(
            context=context,
            namespace=namespace,
            all_namespaces=all_namespaces,
            read_only=read_only,
            kubeconfig=kubeconfig,
            initial_view=initial_view,
        ),
        debug is True,
    )


def main(argv: Sequence[str] | None = None, config: KunoConfig | None = None) -> int:
    kuno_config = config if config is not None else load_config()
    cli_config, debug = parse_args(argv)
    startup_config = merge_startup_config(kuno_config, cli_config)
    if debug:
        logger = _enable_debug_logging()
        logger.info(
            "kuno starting: config=%s startup=%s theme=%s",
            kuno_config.path,
            startup_config,
            kuno_config.theme,
        )

    from kuno.app import SPLASH_LOGO, KunoApp  # noqa: PLC0415

    app = KunoApp(
        startup_config, kuno_config, terminal_palette=_terminal_palette(kuno_config.theme)
    )
    app.debug_enabled = debug
    app.run()
    print(SPLASH_LOGO)
    return 0


def _get_version() -> str:
    try:
        return package_version("kuno")
    except PackageNotFoundError:
        return "development"


def _option(parsed: argparse.Namespace, name: str) -> object:
    value: object = vars(parsed)[name]
    return value


def _unique_value(parser: argparse.ArgumentParser, values: object, option: str) -> str | None:
    if not isinstance(values, list):
        return None
    unique = list(dict.fromkeys(item for item in values if isinstance(item, str)))
    if len(unique) > 1:
        conflicts = ", ".join(repr(value) for value in unique)
        parser.error(f"conflicting values provided for {option}: {conflicts}")
    if len(unique) == 0:
        return None
    return unique[0]


def _enable_debug_logging() -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    if not any(isinstance(handler, logging.FileHandler) for handler in logger.handlers):
        logger.addHandler(logging.FileHandler(DEBUG_LOG_PATH, mode="w", encoding="utf-8"))
    return logger


def _terminal_palette(theme: str) -> Palette | None:
    if theme not in SYSTEM_THEMES:
        return None
    from kuno.system_theme import query_terminal_palette  # noqa: PLC0415

    return query_terminal_palette()
