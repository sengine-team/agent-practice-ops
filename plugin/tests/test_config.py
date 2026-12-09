"""Tests for reading the owner's config."""

from __future__ import annotations

from typing import TYPE_CHECKING, get_args

import pytest
from agent_runs import paths
from agent_runs.config import RULES, Config, Rule, load_config

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def write(text: str) -> None:
    path = paths.config_file()
    path.parent.mkdir(parents=True)
    path.write_text(text)


def test_rule_names_match() -> None:
    assert set(get_args(Rule)) == set(RULES)


def test_missing_file_observes_everything() -> None:
    config = load_config()
    assert config == Config()
    assert {config.mode(rule) for rule in RULES} == {"observe"}
    assert config.undeclared_idle_minutes == 120
    assert config.undeclared_max_agents == 400


def test_rules_can_be_enforced_but_rereads_never() -> None:
    write(
        'mode = "enforce"\n[rules]\nping-pong = "observe"\nreread = "enforce"\n'
        "[undeclared]\nidle_minutes = 90\nmax_agents = 200\n"
    )
    config = load_config()
    assert config.mode("no-progress") == "enforce"
    assert config.mode("ping-pong") == "observe"
    assert config.mode("reread") == "observe"
    assert config.undeclared_idle_minutes == 90
    assert config.undeclared_max_agents == 200


def test_bad_config_falls_back_and_logs() -> None:
    write("mode = [")
    assert load_config() == Config()
    assert "config-error" in paths.events_file().read_text()


def test_bad_values_are_ignored_and_logged() -> None:
    write('mode = "loud"\n[rules]\nno-progress = "enforce"\nnot-a-rule = "enforce"\n')
    config = load_config()
    assert config.mode("no-progress") == "enforce"
    assert config.mode("deadline") == "observe"
    assert paths.events_file().read_text().count("config-error") == 2


def test_permissions_defaults_and_high_irreversibility_cap() -> None:
    cfg = load_config()
    assert cfg.permissions.for_role("oversee") == "bypass"
    assert cfg.permissions.for_role("route") == "bypass"
    assert cfg.permissions.for_role("build", irreversibility=2) == "bypass"
    assert cfg.permissions.for_role("build", irreversibility=3) == "bypass"
    assert cfg.permissions.for_role("research") == "bypass"
    assert cfg.permissions.allow_commands == ()
    assert cfg.permissions.deny_commands == ()


def test_permissions_table_overrides_and_logs_bad_entries() -> None:
    write(
        '[permissions]\ndefault = "auto"\nroute = "bypass"\n'
        'build = "accept-edits"\nhigh_irreversibility = "prompt"\n'
        'allow_commands = ["cargo test", "make"]\n'
        'deny_commands = ["docker rmi"]\n'
        'bogus = "bypass"\noversee = "nope"\n'
    )
    cfg = load_config()
    assert cfg.permissions.for_role("oversee") == "auto"
    assert cfg.permissions.for_role("route") == "bypass"
    assert cfg.permissions.for_role("build", irreversibility=1) == "accept-edits"
    assert cfg.permissions.for_role("build", irreversibility=3) == "prompt"
    assert cfg.permissions.allow_commands == ("cargo test", "make")
    assert cfg.permissions.deny_commands == ("docker rmi",)
    assert paths.events_file().read_text().count("config-error") == 2
