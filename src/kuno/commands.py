"""Typed commands, the command spec table and command-line autocompletion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeAlias

from kuno.ext import get_registry
from kuno.models import ExplorerView, ViewId

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from kuno.models import ClearPodStatus

ArgumentKind: TypeAlias = Literal["none", "context", "namespace", "theme"]
SimpleAction: TypeAlias = Literal[
    "logs",
    "yaml",
    "describe",
    "events",
    "delete",
    "restart",
    "shell",
    "config",
    "back",
    "refresh",
    "keys",
    "about",
    "version",
    "help",
    "trigger",
    "suspend",
    "quit",
    "overview",
]


@dataclass(frozen=True, slots=True)
class SimpleCmd:
    action: SimpleAction
    kind: Literal["simple"] = "simple"


@dataclass(frozen=True, slots=True)
class SwitchViewCmd:
    view: ViewId
    kind: Literal["switch-view"] = "switch-view"


@dataclass(frozen=True, slots=True)
class ExtraActionCmd:
    action_command: str
    kind: Literal["extra-action"] = "extra-action"


@dataclass(frozen=True, slots=True)
class SwitchContextCmd:
    context: str
    kind: Literal["switch-context"] = "switch-context"


@dataclass(frozen=True, slots=True)
class SwitchNamespaceCmd:
    namespace: str | None
    all_namespaces: bool = False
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
    | ExtraActionCmd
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
    if argument is not None and argument.strip().lower() in {"all", "-a", "*"}:
        return SwitchNamespaceCmd(namespace=None, all_namespaces=True)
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
    CommandSpec(
        "clusterrolebindings",
        "List cluster role bindings",
        _fixed(SwitchViewCmd(ExplorerView.CLUSTERROLEBINDINGS)),
        aliases=("crb", "clusterrolebinding"),
    ),
    CommandSpec(
        "clusterroles",
        "List cluster roles",
        _fixed(SwitchViewCmd(ExplorerView.CLUSTERROLES)),
        aliases=("clusterrole",),
    ),
    CommandSpec("config", "Open the kuno config file", _fixed(SimpleCmd("config"))),
    CommandSpec(
        "configmaps",
        "List configmaps",
        _fixed(SwitchViewCmd(ExplorerView.CONFIGMAPS)),
        aliases=("cm",),
    ),
    CommandSpec(
        "containers",
        "Show containers of the selected pod",
        _fixed(SwitchViewCmd(ExplorerView.CONTAINERS)),
    ),
    CommandSpec(
        "contexts", "List Kubernetes contexts", _fixed(SwitchViewCmd(ExplorerView.CONTEXTS))
    ),
    CommandSpec(
        "crds",
        "List custom resource definitions",
        _fixed(SwitchViewCmd(ExplorerView.CRDS)),
        aliases=("crd",),
    ),
    CommandSpec(
        "cronjobs",
        "List cronjobs",
        _fixed(SwitchViewCmd(ExplorerView.CRONJOBS)),
        aliases=("cj", "cronjob"),
    ),
    CommandSpec("ctx", "Switch to the given context", _context, "context"),
    CommandSpec(
        "daemonsets",
        "List daemonsets",
        _fixed(SwitchViewCmd(ExplorerView.DAEMONSETS)),
        aliases=("ds", "daemonset"),
    ),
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
    CommandSpec(
        "endpoints",
        "List endpoint slices",
        _fixed(SwitchViewCmd(ExplorerView.ENDPOINTS)),
        aliases=("ep", "endpointslices"),
    ),
    CommandSpec("events", "Show events for the selected resource", _fixed(SimpleCmd("events"))),
    CommandSpec("help", "Show every command", _fixed(SimpleCmd("help"))),
    CommandSpec("hide-info", "Hide the info panel", _fixed(SetInfoCmd(visible=False))),
    CommandSpec(
        "hpa",
        "List horizontal pod autoscalers",
        _fixed(SwitchViewCmd(ExplorerView.HPA)),
        aliases=("horizontalpodautoscalers",),
    ),
    CommandSpec("info", "Show the info panel", _fixed(SetInfoCmd(visible=True))),
    CommandSpec(
        "ingresses",
        "List ingresses",
        _fixed(SwitchViewCmd(ExplorerView.INGRESSES)),
        aliases=("ing", "ingress"),
    ),
    CommandSpec(
        "jobs",
        "List jobs",
        _fixed(SwitchViewCmd(ExplorerView.JOBS)),
        aliases=("job",),
    ),
    CommandSpec("keys", "Toggle the key hints footer", _fixed(SimpleCmd("keys"))),
    CommandSpec("logs", "Open logs for the selected resource", _fixed(SimpleCmd("logs"))),
    CommandSpec("namespaces", "List namespaces", _fixed(SwitchViewCmd(ExplorerView.NAMESPACES))),
    CommandSpec(
        "netpol",
        "List network policies",
        _fixed(SwitchViewCmd(ExplorerView.NETPOL)),
        aliases=("networkpolicies",),
    ),
    CommandSpec(
        "nodes",
        "List cluster nodes",
        _fixed(SwitchViewCmd(ExplorerView.NODES)),
        aliases=("no", "node"),
    ),
    CommandSpec("ns", "Switch to the given namespace", _namespace, "namespace", ("namespace",)),
    CommandSpec(
        "overview",
        "Show cluster and namespace health overview",
        _fixed(SimpleCmd("overview")),
        aliases=("pulse",),
    ),
    CommandSpec(
        "pdb",
        "List pod disruption budgets",
        _fixed(SwitchViewCmd(ExplorerView.PDB)),
        aliases=("poddisruptionbudgets",),
    ),
    CommandSpec("pods", "List pods", _fixed(SwitchViewCmd(ExplorerView.PODS))),
    CommandSpec(
        "portforwards",
        "List active port-forwards",
        _fixed(SwitchViewCmd(ExplorerView.PORTFORWARDS)),
        aliases=("pf", "portforward"),
    ),
    CommandSpec(
        "pv",
        "List persistent volumes",
        _fixed(SwitchViewCmd(ExplorerView.PV)),
        aliases=("persistentvolumes",),
    ),
    CommandSpec("pvc", "List persistent volume claims", _fixed(SwitchViewCmd(ExplorerView.PVC))),
    CommandSpec("quit", "Quit kuno", _fixed(SimpleCmd("quit")), aliases=("q",)),
    CommandSpec("refresh", "Refresh the current view", _fixed(SimpleCmd("refresh"))),
    CommandSpec(
        "replicasets",
        "List replicasets",
        _fixed(SwitchViewCmd(ExplorerView.REPLICASETS)),
        aliases=("rs", "replicaset"),
    ),
    CommandSpec("restart", "Restart the selected workload", _fixed(SimpleCmd("restart"))),
    CommandSpec(
        "rolebindings",
        "List role bindings",
        _fixed(SwitchViewCmd(ExplorerView.ROLEBINDINGS)),
        aliases=("rb", "rolebinding"),
    ),
    CommandSpec(
        "roles",
        "List roles",
        _fixed(SwitchViewCmd(ExplorerView.ROLES)),
        aliases=("role",),
    ),
    CommandSpec("secrets", "List secrets", _fixed(SwitchViewCmd(ExplorerView.SECRETS))),
    CommandSpec(
        "serviceaccounts",
        "List service accounts",
        _fixed(SwitchViewCmd(ExplorerView.SERVICEACCOUNTS)),
        aliases=("sa",),
    ),
    CommandSpec(
        "services", "List services", _fixed(SwitchViewCmd(ExplorerView.SERVICES)), aliases=("svc",)
    ),
    CommandSpec(
        "shell",
        "Open an interactive shell in the selected pod",
        _fixed(SimpleCmd("shell")),
        aliases=("exec",),
    ),
    CommandSpec(
        "statefulsets",
        "List statefulsets",
        _fixed(SwitchViewCmd(ExplorerView.STATEFULSETS)),
        aliases=("sts",),
    ),
    CommandSpec(
        "storageclasses",
        "List storage classes",
        _fixed(SwitchViewCmd(ExplorerView.STORAGECLASSES)),
        aliases=("sc", "storageclass"),
    ),
    CommandSpec("suspend", "Suspend or resume the selected cronjob", _fixed(SimpleCmd("suspend"))),
    CommandSpec("theme", "Set the theme, or reset it when unnamed", _theme, "theme"),
    CommandSpec("trigger", "Trigger a job from the selected cronjob", _fixed(SimpleCmd("trigger"))),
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


def _extra_command_specs() -> list[CommandSpec]:
    """Build command specs for registered extras, skipping collisions with core."""
    taken = set(_SPECS_BY_NAME)
    specs: list[CommandSpec] = []
    for extra in get_registry().all_extras():
        primary = extra.command.strip().lower()
        if primary and primary not in taken:
            taken.add(primary)
            aliases: list[str] = []
            for raw_alias in extra.aliases:
                alias = raw_alias.strip().lower()
                if alias and alias not in taken:
                    taken.add(alias)
                    aliases.append(alias)
            specs.append(
                CommandSpec(
                    primary,
                    extra.description or f"List {extra.title.lower()}",
                    _fixed(SwitchViewCmd(extra.view_id)),
                    aliases=tuple(aliases),
                )
            )
        for action in extra.actions:
            if action.command is None:
                continue
            cmd = action.command.strip().lower()
            if cmd and cmd not in taken:
                taken.add(cmd)
                specs.append(CommandSpec(cmd, action.label, _fixed(ExtraActionCmd(cmd))))
    return specs


def active_command_specs() -> tuple[CommandSpec, ...]:
    """Return core command specs merged with registered extra commands."""
    extras = _extra_command_specs()
    if not extras:
        return COMMAND_SPECS
    return tuple(sorted((*COMMAND_SPECS, *extras), key=lambda spec: spec.name))


def _active_specs_by_name() -> dict[str, CommandSpec]:
    specs = active_command_specs()
    if specs is COMMAND_SPECS:
        return _SPECS_BY_NAME
    return {name: spec for spec in specs for name in (spec.name, *spec.aliases)}


def active_command_names() -> tuple[str, ...]:
    """Return sorted command names and aliases across core and registered extras."""
    specs = _active_specs_by_name()
    if specs is _SPECS_BY_NAME:
        return COMMAND_NAMES
    return tuple(sorted(specs))


def active_command_descriptions(
    *, aliases: Mapping[str, str] | None = None
) -> tuple[tuple[str, str], ...]:
    """Return display descriptions for core and registered extra commands."""
    specs = active_command_specs()
    described = (
        COMMAND_DESCRIPTIONS
        if specs is COMMAND_SPECS
        else tuple((f":{spec.name}{_LABELS[spec.argument]}", spec.description) for spec in specs)
    )
    alias_map = _normalize_aliases(aliases)
    if not alias_map:
        return described
    extra = tuple(
        (f":{alias}", f"Alias for :{target.lstrip(':').strip()}")
        for alias, target in sorted(alias_map.items())
    )
    return (*described, *extra)


def _normalize_aliases(aliases: Mapping[str, str] | None) -> dict[str, str]:
    """Bare lowercase alias keys mapped to stripped targets, dropping unusable pairs."""
    normalized: dict[str, str] = {}
    for key, target in (aliases or {}).items():
        alias = key.strip().lower()
        expanded = target.strip()
        if alias and expanded and not any(char.isspace() for char in alias):
            normalized[alias] = expanded
    return normalized


def _command_names(alias_map: Mapping[str, str]) -> tuple[str, ...]:
    """Command names plus user aliases, deduplicated and sorted."""
    names = active_command_names()
    if not alias_map:
        return names
    return tuple(sorted({*names, *alias_map}))


def _expand_alias(token: str, argument: str, alias_map: Mapping[str, str]) -> tuple[str, str]:
    """Follow user aliases until the token names a real command."""
    seen: set[str] = set()
    while token in alias_map:
        if token in seen:
            raise ValueError(f"Alias loop: {token}")
        seen.add(token)
        expanded = f"{alias_map[token].lstrip(':').strip()} {argument}".strip()
        if not expanded:
            raise ValueError("Empty command")
        parts = expanded.split(maxsplit=1)
        token = parts[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""
    return token, argument


def parse_command(raw: str, *, aliases: Mapping[str, str] | None = None) -> Command:
    """Parse a command line such as ``:pods`` or ``:ctx prod`` into a typed command."""
    text = raw.strip().removeprefix(":").strip()
    if not text:
        raise ValueError("Empty command")
    parts = text.split(maxsplit=1)
    token = parts[0].lower()
    argument = parts[1].strip() if len(parts) > 1 else ""
    alias_map = _normalize_aliases(aliases)
    if alias_map:
        token, argument = _expand_alias(token, argument, alias_map)
    spec = _active_specs_by_name().get(token)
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
    aliases: Mapping[str, str] | None = None,
) -> list[str]:
    """Return completions for ``raw``, keeping a leading ``:`` the user already typed."""
    leading = raw.lstrip()
    prefix = ":" if leading.startswith(":") else ""
    body = (leading[1:] if prefix else leading).lstrip().replace("\t", " ")
    token, separator, rest = body.partition(" ")
    token = token.lower()
    names = _command_names(_normalize_aliases(aliases))
    if token == "":
        return [f"{prefix}{name}" for name in names]
    if separator == "":
        return [f"{prefix}{name}" for name in names if name.startswith(token)]
    spec = _active_specs_by_name().get(token)
    if spec is None:
        return []
    taken = rest.strip().lower()
    values: Sequence[str] = {"context": contexts, "namespace": namespaces, "theme": themes}.get(
        spec.argument, ()
    )
    if spec.argument == "namespace" and all(value.lower() != "all" for value in values):
        values = ("all", *values)
    matches = [f"{prefix}{token} {value}" for value in values if value.lower().startswith(taken)]
    if not taken and spec.argument in ("namespace", "theme"):
        matches.insert(0, f"{prefix}{token}")
    return matches
