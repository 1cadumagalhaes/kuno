"""Tests for kuno's config loading, saving, and startup merging."""

from __future__ import annotations

from pathlib import Path

import pytest

from kuno.config import (
    DEFAULT_TAIL_LINES,
    DEFAULT_THEME,
    KunoConfig,
    effective_hidden_namespaces,
    effective_read_only,
    load_config,
    merge_startup_config,
    save_config,
)
from kuno.models import LogMode, StartupConfig


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_load_config_returns_defaults_when_the_file_is_missing(tmp_path: Path) -> None:
    config = load_config(tmp_path / "missing" / "config.toml")

    assert config.path == tmp_path / "missing" / "config.toml"
    assert config.theme == DEFAULT_THEME
    assert config.theme == "system"
    assert config.wrap_logs is False
    assert config.timestamps_enabled is False
    assert config.log_mode is LogMode.RAW
    assert config.tail_lines == DEFAULT_TAIL_LINES
    assert config.tail_lines == 500
    assert config.default_context is None
    assert config.default_namespace is None
    assert config.hidden_namespaces == ()
    assert config.hidden_namespaces_by_context == {}
    assert config.read_only is False
    assert config.read_only_by_context == {}


@pytest.mark.parametrize(
    "content",
    ["", "[ui\ntheme = ", "[ui]\ntheme = [1, 2\n"],
    ids=["empty", "unterminated", "invalid-array"],
)
def test_load_config_returns_defaults_for_unreadable_content(tmp_path: Path, content: str) -> None:
    config = load_config(_write(tmp_path / "config.toml", content))

    assert config.theme == DEFAULT_THEME
    assert config.log_mode is LogMode.RAW


def test_load_config_returns_defaults_when_the_path_is_not_a_file(tmp_path: Path) -> None:
    assert load_config(tmp_path).theme == DEFAULT_THEME


def test_load_config_reads_every_section(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "config.toml",
        """[ui]
theme = "gruvbox"

[logs]
wrap = true
timestamps = true
mode = "Structured"
tail_lines = 250

[defaults]
context = "prod"
namespace = "payments"

[namespaces]
hidden = ["kube-system", "monitoring"]

[namespaces.context_overrides.prod]
hidden = []

[namespaces.context_overrides.staging]
hidden = ["debug"]
""",
    )

    config = load_config(path)

    assert config.path == path
    assert config.theme == "gruvbox"
    assert config.wrap_logs is True
    assert config.timestamps_enabled is True
    assert config.log_mode is LogMode.STRUCTURED
    assert config.tail_lines == 250
    assert config.default_context == "prod"
    assert config.default_namespace == "payments"
    assert config.hidden_namespaces == ("kube-system", "monitoring")
    assert config.hidden_namespaces_by_context == {"prod": (), "staging": ("debug",)}


def test_load_config_ignores_invalid_scalar_values(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "config.toml",
        """[ui]
theme = "   "

[logs]
wrap = "yes"
timestamps = 1
mode = "LOUD"

[defaults]
context = ""
namespace = "   "

[namespaces]
hidden = "kube-system"
""",
    )

    config = load_config(path)

    assert config.theme == DEFAULT_THEME
    assert config.wrap_logs is False
    assert config.timestamps_enabled is False
    assert config.log_mode is LogMode.RAW
    assert config.default_context is None
    assert config.default_namespace is None
    assert config.hidden_namespaces == ()


@pytest.mark.parametrize("value", ["0", "-5", "true", '"500"', "1.5"])
def test_tail_lines_must_be_a_positive_integer(tmp_path: Path, value: str) -> None:
    path = _write(tmp_path / "config.toml", f"[logs]\ntail_lines = {value}\n")
    assert load_config(path).tail_lines == DEFAULT_TAIL_LINES


@pytest.mark.parametrize(
    ("value", "expected"),
    [('"structured"', LogMode.STRUCTURED), ('" RAW "', LogMode.RAW), ('"raw"', LogMode.RAW)],
)
def test_log_mode_is_read_case_insensitively(tmp_path: Path, value: str, expected: LogMode) -> None:
    path = _write(tmp_path / "config.toml", f"[logs]\nmode = {value}\n")
    assert load_config(path).log_mode is expected


def test_context_override_without_a_hidden_list_keeps_the_global_list(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "config.toml",
        """[namespaces]
hidden = ["kube-system"]

[namespaces.context_overrides.prod]
only_for = "docs"
""",
    )

    config = load_config(path)

    assert config.hidden_namespaces == ("kube-system",)
    assert config.hidden_namespaces_by_context == {}
    assert effective_hidden_namespaces(config, "prod") == ("kube-system",)


def test_load_config_uses_the_default_path_when_none_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "default.toml", '[ui]\ntheme = "nord"\n')
    monkeypatch.setattr("kuno.config.DEFAULT_CONFIG_PATH", path)

    config = load_config()

    assert config.path == path
    assert config.theme == "nord"


def test_save_config_round_trips_special_characters(tmp_path: Path) -> None:
    context = 'prod "eu" \\ 1'
    config = KunoConfig(
        path=tmp_path / "nested" / "config.toml",
        theme='we"ird \\ theme',
        wrap_logs=True,
        timestamps_enabled=True,
        log_mode=LogMode.STRUCTURED,
        tail_lines=42,
        default_context=context,
        default_namespace="lines\nand\ttabs",
        hidden_namespaces=("kube-system", 'quo"te'),
        hidden_namespaces_by_context={context: (), "staging": ("debug", "monitoring")},
    )

    save_config(config)

    assert config.path.parent.is_dir()
    loaded = load_config(config.path)
    assert loaded == config
    text = config.path.read_text(encoding="utf-8")
    assert '[namespaces.context_overrides."staging"]' in text
    assert 'theme = "we\\"ird \\\\ theme"' in text


def test_save_config_omits_absent_defaults(tmp_path: Path) -> None:
    config = KunoConfig(path=tmp_path / "config.toml")

    save_config(config)

    loaded = load_config(config.path)
    assert loaded == config
    text = config.path.read_text(encoding="utf-8")
    assert "context =" not in text
    assert "namespace =" not in text
    assert "hidden = []" in text


def test_save_config_rewrites_the_file_in_place(tmp_path: Path) -> None:
    config = KunoConfig(path=tmp_path / "config.toml", theme="nord")
    save_config(config)

    config.theme = "gruvbox"
    config.hidden_namespaces = ("kube-system",)
    save_config(config)

    loaded = load_config(config.path)
    assert loaded.theme == "gruvbox"
    assert loaded.hidden_namespaces == ("kube-system",)


def test_effective_hidden_namespaces_prefers_an_explicit_override() -> None:
    config = KunoConfig(
        path=Path("config.toml"),
        hidden_namespaces=("global",),
        hidden_namespaces_by_context={"prod": (), "staging": ("one",)},
    )

    assert effective_hidden_namespaces(config, "staging") == ("one",)
    assert effective_hidden_namespaces(config, "prod") == ()
    assert effective_hidden_namespaces(config, "other") == ("global",)
    assert effective_hidden_namespaces(config, None) == ("global",)


def test_merge_startup_config_lets_cli_values_win() -> None:
    config = KunoConfig(
        path=Path("config.toml"),
        default_context="cfg-context",
        default_namespace="cfg-namespace",
    )

    merged = merge_startup_config(
        config, StartupConfig(context="cli-context", namespace="cli-namespace")
    )

    assert merged == StartupConfig(context="cli-context", namespace="cli-namespace")


@pytest.mark.parametrize(
    ("cli_context", "cli_namespace"),
    [("   ", ""), (None, None), ("\t", "\n")],
    ids=["blank", "missing", "whitespace"],
)
def test_merge_startup_config_treats_blank_cli_values_as_absent(
    cli_context: str | None, cli_namespace: str | None
) -> None:
    config = KunoConfig(
        path=Path("config.toml"),
        default_context="cfg-context",
        default_namespace="cfg-namespace",
    )

    merged = merge_startup_config(
        config, StartupConfig(context=cli_context, namespace=cli_namespace)
    )

    assert merged == StartupConfig(context="cfg-context", namespace="cfg-namespace")


def test_merge_startup_config_keeps_absent_values_absent() -> None:
    merged = merge_startup_config(KunoConfig(path=Path("config.toml")), StartupConfig())
    assert merged == StartupConfig(context=None, namespace=None)


def test_load_and_round_trip_read_only_settings(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "config.toml",
        """[safety]
read_only = true

[contexts."prod"]
read_only = true

[contexts."dev"]
read_only = false

[contexts."ignored"]
read_only = "yes"
""",
    )

    config = load_config(path)
    assert config.read_only is True
    assert config.read_only_by_context == {"prod": True, "dev": False}

    saved = KunoConfig(
        path=tmp_path / "roundtrip.toml",
        read_only=True,
        read_only_by_context={'prod "eu"': True, "dev": False},
    )
    save_config(saved)
    assert load_config(saved.path) == saved

    minimal = KunoConfig(path=tmp_path / "minimal.toml")
    save_config(minimal)
    text = minimal.path.read_text(encoding="utf-8")
    assert "[safety]" not in text
    assert "[contexts." not in text


def test_effective_read_only_precedence() -> None:
    config = KunoConfig(
        path=Path("config.toml"),
        read_only=True,
        read_only_by_context={"dev": False, "prod": True},
    )

    assert effective_read_only(config, "dev") is False
    assert effective_read_only(config, "prod") is True
    assert effective_read_only(config, "other") is True
    assert effective_read_only(config, None) is True
    assert effective_read_only(config, "dev", cli_read_only=True) is True


def test_merge_startup_config_preserves_all_namespaces_and_read_only() -> None:
    config = KunoConfig(
        path=Path("config.toml"),
        default_context="cfg-context",
        default_namespace="cfg-namespace",
    )

    merged = merge_startup_config(
        config,
        StartupConfig(all_namespaces=True, read_only=True),
    )

    assert merged == StartupConfig(
        context="cfg-context",
        namespace="cfg-namespace",
        all_namespaces=True,
        read_only=True,
    )


def test_load_config_reads_aliases_and_favorites(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "config.toml",
        """[aliases]
"gp" = "pods"
" NS " = " ns payments "
"keep" = "ctx prod"
"two words" = "pods"
"blank" = "   "
"number" = 1

[favorites]
contexts = ["prod", " prod ", "", "stage", 7, "prod"]
namespaces = ["payments", "payments", "billing"]
""",
    )

    config = load_config(path)

    assert config.aliases == {"gp": "pods", "ns": "ns payments", "keep": "ctx prod"}
    assert config.favorite_contexts == ("prod", "stage")
    assert config.favorite_namespaces == ("payments", "billing")


def test_load_config_defaults_aliases_and_favorites(tmp_path: Path) -> None:
    config = load_config(tmp_path / "missing.toml")

    assert config.aliases == {}
    assert config.favorite_contexts == ()
    assert config.favorite_namespaces == ()


@pytest.mark.parametrize(
    "content",
    [
        'aliases = "gp"\nfavorites = "prod"',
        '[aliases]\n"gp" = ["pods"]\n[favorites]\ncontexts = "prod"\n',
        "[favorites]\ncontexts = 3\nnamespaces = 4\n",
    ],
)
def test_load_config_ignores_malformed_alias_and_favorite_entries(
    tmp_path: Path, content: str
) -> None:
    config = load_config(_write(tmp_path / "config.toml", content))

    assert config.aliases == {}
    assert config.favorite_contexts == ()
    assert config.favorite_namespaces == ()


def test_save_config_writes_aliases_and_favorites(tmp_path: Path) -> None:
    config = KunoConfig(
        path=tmp_path / "config.toml",
        aliases={"pp": "ns payments", "gp": "pods"},
        favorite_contexts=("prod",),
        favorite_namespaces=("payments", "billing"),
    )

    save_config(config)

    text = config.path.read_text(encoding="utf-8")
    aliases = text.split("[aliases]\n", 1)[1].split("\n", 2)
    assert aliases[0] == '"gp" = "pods"'
    assert aliases[1] == '"pp" = "ns payments"'
    assert text.index("[aliases]") < text.index("[favorites]")
    assert 'contexts = ["prod"]' in text
    assert 'namespaces = ["payments", "billing"]' in text
    assert load_config(config.path) == config


@pytest.mark.parametrize(
    ("favorite_contexts", "favorite_namespaces", "expected"),
    [
        ((), (), ()),
        (("prod",), (), ('contexts = ["prod"]',)),
        ((), ("payments",), ('namespaces = ["payments"]',)),
        (
            ("prod",),
            ("payments",),
            ('contexts = ["prod"]', 'namespaces = ["payments"]'),
        ),
    ],
)
def test_save_config_omits_empty_alias_and_favorite_sections(
    tmp_path: Path,
    favorite_contexts: tuple[str, ...],
    favorite_namespaces: tuple[str, ...],
    expected: tuple[str, ...],
) -> None:
    config = KunoConfig(
        path=tmp_path / "config.toml",
        favorite_contexts=favorite_contexts,
        favorite_namespaces=favorite_namespaces,
    )

    save_config(config)

    text = config.path.read_text(encoding="utf-8")
    assert "[aliases]" not in text
    assert ("[favorites]" in text) is bool(expected)
    for line in expected:
        assert line in text
    assert load_config(config.path) == config


def test_merge_startup_config_preserves_the_initial_view() -> None:
    merged = merge_startup_config(
        KunoConfig(path=Path("config.toml")), StartupConfig(initial_view="overview")
    )

    assert merged == StartupConfig(initial_view="overview")


@pytest.mark.parametrize("view", [None, "", "   ", "\t"])
def test_merge_startup_config_normalizes_a_blank_initial_view(view: str | None) -> None:
    merged = merge_startup_config(
        KunoConfig(path=Path("config.toml")), StartupConfig(initial_view=view)
    )

    assert merged == StartupConfig(initial_view=None)
