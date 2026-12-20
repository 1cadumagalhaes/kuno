"""Tests for command parsing, the command spec table, and completion."""

from __future__ import annotations

import pytest

from kuno.commands import (
    COMMAND_DESCRIPTIONS,
    COMMAND_NAMES,
    COMMAND_SPECS,
    ClearPodsCmd,
    Command,
    SetInfoCmd,
    SetThemeCmd,
    SimpleCmd,
    SwitchContextCmd,
    SwitchNamespaceCmd,
    SwitchViewCmd,
    active_command_descriptions,
    parse_command,
    suggest_commands,
)
from kuno.models import ExplorerView

_CONTEXTS = ["dev", "prod"]
_NAMESPACES = ["airflow", "billing"]
_THEMES = ["gruvbox", "nord"]


def _suggest(raw: str) -> list[str]:
    return suggest_commands(raw, contexts=_CONTEXTS, namespaces=_NAMESPACES, themes=_THEMES)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (":about", SimpleCmd("about")),
        (":version", SimpleCmd("version")),
        (":logs", SimpleCmd("logs")),
        (":yaml", SimpleCmd("yaml")),
        (":describe", SimpleCmd("describe")),
        (":events", SimpleCmd("events")),
        (":restart", SimpleCmd("restart")),
        (":back", SimpleCmd("back")),
        (":refresh", SimpleCmd("refresh")),
        (":keys", SimpleCmd("keys")),
        (":config", SimpleCmd("config")),
        (":help", SimpleCmd("help")),
        (":quit", SimpleCmd("quit")),
        (":del", SimpleCmd("delete")),
        (":pods", SwitchViewCmd(ExplorerView.PODS)),
        (":portforwards", SwitchViewCmd(ExplorerView.PORTFORWARDS)),
        (":containers", SwitchViewCmd(ExplorerView.CONTAINERS)),
        (":contexts", SwitchViewCmd(ExplorerView.CONTEXTS)),
        (":crds", SwitchViewCmd(ExplorerView.CRDS)),
        (":namespaces", SwitchViewCmd(ExplorerView.NAMESPACES)),
        (":pvc", SwitchViewCmd(ExplorerView.PVC)),
        (":secrets", SwitchViewCmd(ExplorerView.SECRETS)),
        (":configmaps", SwitchViewCmd(ExplorerView.CONFIGMAPS)),
        (":ctx prod", SwitchContextCmd(context="prod")),
        (":ns airflow", SwitchNamespaceCmd(namespace="airflow")),
        (":ns", SwitchNamespaceCmd(namespace=None)),
        (":ns all", SwitchNamespaceCmd(namespace=None, all_namespaces=True)),
        (":ns -A", SwitchNamespaceCmd(namespace=None, all_namespaces=True)),
        (":ns *", SwitchNamespaceCmd(namespace=None, all_namespaces=True)),
        (":clear-failed", ClearPodsCmd("Failed")),
        (":clear-succeeded", ClearPodsCmd("Succeeded")),
        (":clear-evicted", ClearPodsCmd("Evicted")),
        (":theme nord", SetThemeCmd(theme="nord")),
        (":theme", SetThemeCmd(theme=None)),
        (":info", SetInfoCmd(visible=True)),
        (":hide-info", SetInfoCmd(visible=False)),
        (":clusterrolebindings", SwitchViewCmd(ExplorerView.CLUSTERROLEBINDINGS)),
        (":clusterroles", SwitchViewCmd(ExplorerView.CLUSTERROLES)),
        (":cronjobs", SwitchViewCmd(ExplorerView.CRONJOBS)),
        (":daemonsets", SwitchViewCmd(ExplorerView.DAEMONSETS)),
        (":endpoints", SwitchViewCmd(ExplorerView.ENDPOINTS)),
        (":hpa", SwitchViewCmd(ExplorerView.HPA)),
        (":ingresses", SwitchViewCmd(ExplorerView.INGRESSES)),
        (":jobs", SwitchViewCmd(ExplorerView.JOBS)),
        (":netpol", SwitchViewCmd(ExplorerView.NETPOL)),
        (":nodes", SwitchViewCmd(ExplorerView.NODES)),
        (":pdb", SwitchViewCmd(ExplorerView.PDB)),
        (":overview", SimpleCmd("overview")),
        (":pv", SwitchViewCmd(ExplorerView.PV)),
        (":replicasets", SwitchViewCmd(ExplorerView.REPLICASETS)),
        (":rolebindings", SwitchViewCmd(ExplorerView.ROLEBINDINGS)),
        (":roles", SwitchViewCmd(ExplorerView.ROLES)),
        (":serviceaccounts", SwitchViewCmd(ExplorerView.SERVICEACCOUNTS)),
        (":storageclasses", SwitchViewCmd(ExplorerView.STORAGECLASSES)),
        (":suspend", SimpleCmd("suspend")),
        (":trigger", SimpleCmd("trigger")),
        (":shell", SimpleCmd("shell")),
    ],
)
def test_parse_command_builds_every_command_variant(raw: str, expected: Command) -> None:
    assert parse_command(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (":deploy", SwitchViewCmd(ExplorerView.DEPLOYMENTS)),
        (":deployments", SwitchViewCmd(ExplorerView.DEPLOYMENTS)),
        (":crd", SwitchViewCmd(ExplorerView.CRDS)),
        (":crds", SwitchViewCmd(ExplorerView.CRDS)),
        (":svc", SwitchViewCmd(ExplorerView.SERVICES)),
        (":services", SwitchViewCmd(ExplorerView.SERVICES)),
        (":sts", SwitchViewCmd(ExplorerView.STATEFULSETS)),
        (":statefulsets", SwitchViewCmd(ExplorerView.STATEFULSETS)),
        (":delete", SimpleCmd("delete")),
        (":namespace airflow", SwitchNamespaceCmd(namespace="airflow")),
        (":namespace", SwitchNamespaceCmd(namespace=None)),
        (":cm", SwitchViewCmd(ExplorerView.CONFIGMAPS)),
        (":configmaps", SwitchViewCmd(ExplorerView.CONFIGMAPS)),
        (":crb", SwitchViewCmd(ExplorerView.CLUSTERROLEBINDINGS)),
        (":clusterrolebinding", SwitchViewCmd(ExplorerView.CLUSTERROLEBINDINGS)),
        (":clusterrole", SwitchViewCmd(ExplorerView.CLUSTERROLES)),
        (":cj", SwitchViewCmd(ExplorerView.CRONJOBS)),
        (":cronjob", SwitchViewCmd(ExplorerView.CRONJOBS)),
        (":ds", SwitchViewCmd(ExplorerView.DAEMONSETS)),
        (":daemonset", SwitchViewCmd(ExplorerView.DAEMONSETS)),
        (":ep", SwitchViewCmd(ExplorerView.ENDPOINTS)),
        (":endpointslices", SwitchViewCmd(ExplorerView.ENDPOINTS)),
        (":horizontalpodautoscalers", SwitchViewCmd(ExplorerView.HPA)),
        (":ing", SwitchViewCmd(ExplorerView.INGRESSES)),
        (":ingress", SwitchViewCmd(ExplorerView.INGRESSES)),
        (":job", SwitchViewCmd(ExplorerView.JOBS)),
        (":networkpolicies", SwitchViewCmd(ExplorerView.NETPOL)),
        (":no", SwitchViewCmd(ExplorerView.NODES)),
        (":node", SwitchViewCmd(ExplorerView.NODES)),
        (":poddisruptionbudgets", SwitchViewCmd(ExplorerView.PDB)),
        (":persistentvolumes", SwitchViewCmd(ExplorerView.PV)),
        (":rs", SwitchViewCmd(ExplorerView.REPLICASETS)),
        (":replicaset", SwitchViewCmd(ExplorerView.REPLICASETS)),
        (":rb", SwitchViewCmd(ExplorerView.ROLEBINDINGS)),
        (":rolebinding", SwitchViewCmd(ExplorerView.ROLEBINDINGS)),
        (":role", SwitchViewCmd(ExplorerView.ROLES)),
        (":sa", SwitchViewCmd(ExplorerView.SERVICEACCOUNTS)),
        (":sc", SwitchViewCmd(ExplorerView.STORAGECLASSES)),
        (":storageclass", SwitchViewCmd(ExplorerView.STORAGECLASSES)),
        (":q", SimpleCmd("quit")),
        (":quit", SimpleCmd("quit")),
        (":pf", SwitchViewCmd(ExplorerView.PORTFORWARDS)),
        (":portforward", SwitchViewCmd(ExplorerView.PORTFORWARDS)),
        (":portforwards", SwitchViewCmd(ExplorerView.PORTFORWARDS)),
        (":exec", SimpleCmd("shell")),
        (":shell", SimpleCmd("shell")),
        (":pulse", SimpleCmd("overview")),
    ],
)
def test_parse_command_resolves_aliases(raw: str, expected: Command) -> None:
    assert parse_command(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [":pods", "pods", "  :pods  ", "\t:pods\n", ": PODS", ":PoDs", ":pods "],
)
def test_parse_command_tolerates_whitespace_case_and_a_leading_colon(raw: str) -> None:
    assert parse_command(raw) == SwitchViewCmd(ExplorerView.PODS)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (":ns  airflow ", SwitchNamespaceCmd(namespace="airflow")),
        (":ns\tairflow", SwitchNamespaceCmd(namespace="airflow")),
        (":ctx   prod", SwitchContextCmd(context="prod")),
        (":theme\tnord", SetThemeCmd(theme="nord")),
        (":theme   gruvbox vim", SetThemeCmd(theme="gruvbox vim")),
    ],
)
def test_parse_command_strips_the_argument(raw: str, expected: Command) -> None:
    assert parse_command(raw) == expected


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("", "Empty command"),
        (":", "Empty command"),
        ("   ", "Empty command"),
        (":\t\n", "Empty command"),
        (":nope", "Unknown command: nope"),
        ("::pods", r"Unknown command: :pods"),
        (":pods:", "Unknown command: pods:"),
        (":ctx:", "Unknown command: ctx:"),
        (":pods extra", "Command 'pods' does not take arguments"),
        (":about x", "Command 'about' does not take arguments"),
        (":clear-failed x", "Command 'clear-failed' does not take arguments"),
        (":q extra", "Command 'q' does not take arguments"),
        (":quit extra", "Command 'quit' does not take arguments"),
        (":pf extra", "Command 'pf' does not take arguments"),
        (":shell extra", "Command 'shell' does not take arguments"),
        (":overview extra", "Command 'overview' does not take arguments"),
        (":pulse extra", "Command 'pulse' does not take arguments"),
        (":ctx", "Command 'ctx' requires an argument"),
        (":ctx   ", "Command 'ctx' requires an argument"),
    ],
)
def test_parse_command_rejects_invalid_input(raw: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse_command(raw)


def test_command_names_are_unique_and_sorted() -> None:
    alias_count = sum(len(spec.aliases) for spec in COMMAND_SPECS)

    assert len(COMMAND_NAMES) == len(COMMAND_SPECS) + alias_count
    assert len(COMMAND_NAMES) == 93
    assert list(COMMAND_NAMES) == sorted(COMMAND_NAMES)
    assert len(set(COMMAND_NAMES)) == len(COMMAND_NAMES)


def test_every_spec_resolves_through_its_name_and_aliases() -> None:
    for spec in COMMAND_SPECS:
        argument = "prod" if spec.argument == "context" else None
        expected = spec.build(argument)

        assert parse_command(f":{spec.name} {argument or ''}".strip()) == expected
        for alias in spec.aliases:
            assert parse_command(f":{alias} {argument or ''}".strip()) == expected


def test_command_descriptions_hang_off_the_canonical_specs() -> None:
    described = dict(COMMAND_DESCRIPTIONS)

    assert described[":pods"] == "List pods"
    assert described[":overview"] == "Show cluster and namespace health overview"
    assert described[":portforwards"] == "List active port-forwards"
    assert described[":shell"] == "Open an interactive shell in the selected pod"
    assert described[":ctx <context>"] == "Switch to the given context"
    assert described[":ns [namespace]"] == "Switch to the given namespace"
    assert described[":theme [theme]"] == "Set the theme, or reset it when unnamed"
    assert described[":quit"] == "Quit kuno"
    assert len(COMMAND_DESCRIPTIONS) == len(COMMAND_SPECS)


def test_suggest_commands_lists_every_command_without_a_prefix() -> None:
    assert _suggest("") == list(COMMAND_NAMES)
    assert _suggest("   ") == list(COMMAND_NAMES)
    assert _suggest("\t") == list(COMMAND_NAMES)


def test_suggest_commands_keeps_a_typed_colon() -> None:
    assert _suggest(":") == [f":{name}" for name in COMMAND_NAMES]
    assert _suggest("  :po") == [":poddisruptionbudgets", ":pods", ":portforward", ":portforwards"]
    assert _suggest("\t:pv") == [":pv", ":pvc"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("co", ["config", "configmaps", "containers", "contexts"]),
        ("cr", ["crb", "crd", "crds", "cronjob", "cronjobs"]),
        ("de", ["del", "delete", "deploy", "deployments", "describe"]),
        ("in", ["info", "ing", "ingress", "ingresses"]),
        ("ov", ["overview"]),
        ("pu", ["pulse"]),
        ("sv", ["svc"]),
        ("st", ["statefulsets", "storageclass", "storageclasses", "sts"]),
        (
            "n",
            [
                "namespace",
                "namespaces",
                "netpol",
                "networkpolicies",
                "no",
                "node",
                "nodes",
                "ns",
            ],
        ),
        ("q", ["q", "quit"]),
        ("pf", ["pf"]),
        ("sh", ["shell"]),
        ("ex", ["exec"]),
        ("zz", []),
        ("PODS", ["pods"]),
    ],
)
def test_suggest_commands_matches_command_prefixes(raw: str, expected: list[str]) -> None:
    assert _suggest(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ctx ", ["ctx dev", "ctx prod"]),
        ("ctx p", ["ctx prod"]),
        (":ctx d", [":ctx dev"]),
        ("ctx zzz", []),
        ("ctx pr od", []),
    ],
)
def test_suggest_commands_completes_context_values(raw: str, expected: list[str]) -> None:
    assert _suggest(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ns ", ["ns", "ns all", "ns airflow", "ns billing"]),
        ("ns bi", ["ns billing"]),
        (":ns\tair", [":ns airflow"]),
        (":ns a", [":ns all", ":ns airflow"]),
        (":namespace a", [":namespace all", ":namespace airflow"]),
        ("ns zzz", []),
    ],
)
def test_suggest_commands_completes_namespace_values(raw: str, expected: list[str]) -> None:
    assert _suggest(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("theme ", ["theme", "theme gruvbox", "theme nord"]),
        ("theme n", ["theme nord"]),
        (":theme g", [":theme gruvbox"]),
        ("theme zzz", []),
    ],
)
def test_suggest_commands_completes_theme_values(raw: str, expected: list[str]) -> None:
    assert _suggest(raw) == expected


@pytest.mark.parametrize("raw", ["pods ", "pods x", "nope ", ":nope ", "help arg"])
def test_suggest_commands_returns_nothing_for_arguments_of_argumentless_commands(
    raw: str,
) -> None:
    assert _suggest(raw) == []


_USER_ALIASES = {"gp": "pods", "pulse2": "overview", "pp": "ns payments"}


def _suggest_with_aliases(raw: str) -> list[str]:
    return suggest_commands(
        raw,
        contexts=_CONTEXTS,
        namespaces=_NAMESPACES,
        themes=_THEMES,
        aliases=_USER_ALIASES,
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (":gp", SwitchViewCmd(ExplorerView.PODS)),
        (":GP", SwitchViewCmd(ExplorerView.PODS)),
        (":pulse2", SimpleCmd("overview")),
        (":pp", SwitchNamespaceCmd(namespace="payments")),
        (":pp billing", SwitchNamespaceCmd(namespace="payments billing")),
    ],
)
def test_parse_command_expands_user_aliases(raw: str, expected: Command) -> None:
    assert parse_command(raw, aliases=_USER_ALIASES) == expected


@pytest.mark.parametrize(
    ("raw", "aliases", "expected"),
    [
        (":p", {"p": ":pods"}, SwitchViewCmd(ExplorerView.PODS)),
        (":p", {" P ": " pods "}, SwitchViewCmd(ExplorerView.PODS)),
        (":c prod", {"c": "ctx"}, SwitchContextCmd(context="prod")),
        (":a", {"a": "b", "b": "pods"}, SwitchViewCmd(ExplorerView.PODS)),
    ],
)
def test_parse_command_normalizes_user_aliases(
    raw: str, aliases: dict[str, str], expected: Command
) -> None:
    assert parse_command(raw, aliases=aliases) == expected


@pytest.mark.parametrize(
    "aliases",
    [
        {},
        {"p q": "pods"},
        {" ": "pods"},
        {"p": "   "},
        {"p": "\t"},
    ],
)
def test_parse_command_ignores_unusable_aliases(aliases: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="Unknown command: p"):
        parse_command(":p", aliases=aliases)


def test_parse_command_ignores_aliases_keyed_with_a_leading_colon() -> None:
    with pytest.raises(ValueError, match="Unknown command: p"):
        parse_command(":p", aliases={":p": "pods"})


@pytest.mark.parametrize(
    ("aliases", "match"),
    [
        ({"a": "a"}, "Alias loop: a"),
        ({"a": "b", "b": "a"}, "Alias loop: a"),
        ({"x": ":", "a": "x"}, "Empty command"),
    ],
)
def test_parse_command_rejects_alias_loops(aliases: dict[str, str], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse_command(":a", aliases=aliases)


def test_parse_command_without_aliases_is_unchanged() -> None:
    for aliases in (None, {}):
        with pytest.raises(ValueError, match="Unknown command: gp"):
            parse_command(":gp", aliases=aliases)


def test_parse_command_expands_an_alias_to_an_unknown_command() -> None:
    with pytest.raises(ValueError, match="Unknown command: nope"):
        parse_command(":p", aliases={"p": "nope"})


def test_suggest_commands_includes_user_alias_names() -> None:
    suggestions = _suggest_with_aliases("")

    assert suggestions == sorted({*COMMAND_NAMES, *_USER_ALIASES})
    assert _suggest_with_aliases(":gp") == [":gp"]
    assert _suggest_with_aliases("pu") == ["pulse", "pulse2"]


def test_suggest_commands_dedupes_aliases_that_shadow_command_names() -> None:
    shadowed = suggest_commands(
        ":po",
        contexts=_CONTEXTS,
        namespaces=_NAMESPACES,
        themes=_THEMES,
        aliases={"pods": "deploy"},
    )

    assert shadowed == [":poddisruptionbudgets", ":pods", ":portforward", ":portforwards"]


def test_suggest_commands_keeps_suggestions_unchanged_without_aliases() -> None:
    assert _suggest_with_aliases("zz") == _suggest("zz") == []
    assert _suggest_with_aliases("pv") == _suggest("pv") == ["pv", "pvc"]


def test_active_command_descriptions_is_unchanged_without_aliases() -> None:
    assert active_command_descriptions() == COMMAND_DESCRIPTIONS
    assert active_command_descriptions(aliases=None) == COMMAND_DESCRIPTIONS
    assert active_command_descriptions(aliases={}) == COMMAND_DESCRIPTIONS


def test_active_command_descriptions_appends_sorted_aliases() -> None:
    described = active_command_descriptions(aliases=_USER_ALIASES)

    assert described[: len(COMMAND_DESCRIPTIONS)] == COMMAND_DESCRIPTIONS
    assert described[len(COMMAND_DESCRIPTIONS) :] == (
        (":gp", "Alias for :pods"),
        (":pp", "Alias for :ns payments"),
        (":pulse2", "Alias for :overview"),
    )
