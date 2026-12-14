"""Typed commands, the command spec table and command-line autocompletion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeAlias

from kuno.models import ExplorerView

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from kuno.models import ClearPodStatus

ArgumentKind: TypeAlias = Literal["none", "context", "namespace", "theme"]
SimpleAction: TypeAlias = Literal[
    "logs",
    "yaml",
    "describe",
    "events",
    "delete",
    "restart",
    "config",
    "back",
    "refresh",
    "keys",
    "about",
    "version",
    "help",
]


@dataclass(frozen=True, slots=True)
class SimpleCmd:
    action: SimpleAction
    kind: Literal["simple"] = "simple"


@dataclass(frozen=True, slots=True)
class SwitchViewCmd:
    view: ExplorerView
    kind: Literal["switch-view"] = "switch-view"


@dataclass(frozen=True, slots=True)
class SwitchContextCmd:
    context: str
    kind: Literal["switch-context"] = "switch-context"


@dataclass(frozen=True, slots=True)
class SwitchNamespaceCmd:
    namespace: str | None
    kind: Literal["switch-namespace"] = "switch-namespace"


@dataclass(frozen=True, slots=True)
class ClearPodsCmd:
    status: ClearPodStatus
    kind: Literal["clear-pods"] = "clear-pods"


@dataclass(frozen=True, slots=True)
class SetThemeCmd:
    theme: str | None
    kind: Literal["set-theme"] = "set-theme"


@dataclass(frozen=True, slots=True)
class SetInfoCmd:
    visible: bool
    kind: Literal["set-info"] = "set-info"


Command: TypeAlias = (
    SimpleCmd
    | SwitchViewCmd
    | SwitchContextCmd
    | SwitchNamespaceCmd
    | ClearPodsCmd
    | SetThemeCmd
    | SetInfoCmd
)


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """One command: how to build it, plus the argument domain used to complete it."""

    name: str
    description: str
    build: Callable[[str | None], Command]
    argument: ArgumentKind = "none"
    aliases: tuple[str, ...] = ()


def _fixed(command: Command) -> Callable[[str | None], Command]:
    def build(_argument: str | None) -> Command:
        return command

    return build


def _context(argument: str | None) -> Command:
    if argument is None:
        raise ValueError("This command requires an argument")
    return SwitchContextCmd(context=argument)


def _namespace(argument: str | None) -> Command:
    return SwitchNamespaceCmd(namespace=argument)


def _theme(argument: str | None) -> Command:
    return SetThemeCmd(theme=argument)


COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec("about", "Show the about screen", _fixed(SimpleCmd("about"))),
    CommandSpec("back", "Go back to the previous view", _fixed(SimpleCmd("back"))),
    CommandSpec(
        "clear-evicted", "Delete Evicted pods in this namespace", _fixed(ClearPodsCmd("Evicted"))
    ),
    CommandSpec(
        "clear-failed", "Delete Failed pods in this namespace", _fixed(ClearPodsCmd("Failed"))
    ),
    CommandSpec(
        "clear-succeeded",
        "Delete Succeeded pods in this namespace",
        _fixed(ClearPodsCmd("Succeeded")),
    ),
    CommandSpec("config", "Open the kuno config file", _fixed(SimpleCmd("config"))),
    CommandSpec(
        "containers",
        "Show containers of the selected pod",
        _fixed(SwitchViewCmd(ExplorerView.CONTAINERS)),
    ),
    CommandSpec(
        "contexts", "List Kubernetes contexts", _fixed(SwitchViewCmd(ExplorerView.CONTEXTS))
    ),
    CommandSpec("ctx", "Switch to the given context", _context, "context"),
    CommandSpec(
        "del", "Delete the selected resource", _fixed(SimpleCmd("delete")), aliases=("delete",)
    ),
    CommandSpec(
        "deployments",
        "List deployments",
        _fixed(SwitchViewCmd(ExplorerView.DEPLOYMENTS)),
        aliases=("deploy",),
    ),
    CommandSpec("describe", "Describe the selected resource", _fixed(SimpleCmd("describe"))),
    CommandSpec("events", "Show events for the selected resource", _fixed(SimpleCmd("events"))),
    CommandSpec("help", "Show every command", _fixed(SimpleCmd("help"))),
    CommandSpec("hide-info", "Hide the info panel", _fixed(SetInfoCmd(visible=False))),
    CommandSpec("info", "Show the info panel", _fixed(SetInfoCmd(visible=True))),
    CommandSpec("keys", "Toggle the key hints footer", _fixed(SimpleCmd("keys"))),
    CommandSpec("logs", "Open logs for the selected resource", _fixed(SimpleCmd("logs"))),
    CommandSpec("namespaces", "List namespaces", _fixed(SwitchViewCmd(ExplorerView.NAMESPACES))),
    CommandSpec("ns", "Switch to the given namespace", _namespace, "namespace", ("namespace",)),
    CommandSpec("pods", "List pods", _fixed(SwitchViewCmd(ExplorerView.PODS))),
    CommandSpec("pvc", "List persistent volume claims", _fixed(SwitchViewCmd(ExplorerView.PVC))),
    CommandSpec("refresh", "Refresh the current view", _fixed(SimpleCmd("refresh"))),
    CommandSpec("restart", "Restart the selected workload", _fixed(SimpleCmd("restart"))),
    CommandSpec("secrets", "List secrets", _fixed(SwitchViewCmd(ExplorerView.SECRETS))),
    CommandSpec(
        "services", "List services", _fixed(SwitchViewCmd(ExplorerView.SERVICES)), aliases=("svc",)
    ),
    CommandSpec(
        "statefulsets",
        "List statefulsets",
        _fixed(SwitchViewCmd(ExplorerView.STATEFULSETS)),
        aliases=("sts",),
    ),
    CommandSpec("theme", "Set the theme, or reset it when unnamed", _theme, "theme"),
    CommandSpec("version", "Show the kuno version", _fixed(SimpleCmd("version"))),
    CommandSpec("yaml", "Show the YAML of the selected resource", _fixed(SimpleCmd("yaml"))),
)

_SPECS_BY_NAME: dict[str, CommandSpec] = {
    name: spec for spec in COMMAND_SPECS for name in (spec.name, *spec.aliases)
}

COMMAND_NAMES: tuple[str, ...] = tuple(sorted(_SPECS_BY_NAME))

_LABELS: dict[ArgumentKind, str] = {
    "none": "",
    "context": " <context>",
    "namespace": " [namespace]",
    "theme": " [theme]",
}

COMMAND_DESCRIPTIONS: tuple[tuple[str, str], ...] = tuple(
    (f":{spec.name}{_LABELS[spec.argument]}", spec.description) for spec in COMMAND_SPECS
)


def parse_command(raw: str) -> Command:
    """Parse a command line such as ``:pods`` or ``:ctx prod`` into a typed command."""
    text = raw.strip().removeprefix(":").strip()
    if not text:
        raise ValueError("Empty command")
    parts = text.split(maxsplit=1)
    token = parts[0].lower()
    argument = parts[1].strip() if len(parts) > 1 else ""
    spec = _SPECS_BY_NAME.get(token)
    if spec is None:
        raise ValueError(f"Unknown command: {token}")
    if spec.argument == "none" and argument:
        raise ValueError(f"Command '{token}' does not take arguments")
    if spec.argument == "context" and not argument:
        raise ValueError(f"Command '{token}' requires an argument")
    return spec.build(argument or None)


def suggest_commands(
    raw: str,
    *,
    contexts: Sequence[str],
    namespaces: Sequence[str],
    themes: Sequence[str],
) -> list[str]:
    """Return completions for ``raw``, keeping a leading ``:`` the user already typed."""
    leading = raw.lstrip()
    prefix = ":" if leading.startswith(":") else ""
    body = (leading[1:] if prefix else leading).lstrip().replace("\t", " ")
    token, separator, rest = body.partition(" ")
    token = token.lower()
    if token == "":
        return [f"{prefix}{name}" for name in COMMAND_NAMES]
    if separator == "":
        return [f"{prefix}{name}" for name in COMMAND_NAMES if name.startswith(token)]
    spec = _SPECS_BY_NAME.get(token)
    if spec is None:
        return []
    taken = rest.strip().lower()
    values = {"context": contexts, "namespace": namespaces, "theme": themes}.get(spec.argument, ())
    matches = [f"{prefix}{token} {value}" for value in values if value.lower().startswith(taken)]
    if not taken and spec.argument in ("namespace", "theme"):
        matches.insert(0, f"{prefix}{token}")
    return matches
