"""Tests for Agent Practice Sprawl module mapping."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_runs import modules, sprawl_api

if TYPE_CHECKING:
    from pathlib import Path

GROWTH = """[growth]
tests = ["checks/**"]

[[module]]
name = "proofs"
paths = ["src/proofs/**"]
budget_lines = 1000
reason = "proofs"
"""


def test_sprawl_command_uses_its_own_python_environment() -> None:
    """The installed command provides the supported parser API environment."""
    command = modules.sprawl_command()
    assert command is not None
    assert sprawl_api.command_python(command) is not None


def test_no_sprawl_toml_every_path_unassigned(tmp_path: Path) -> None:
    found = modules.load_modules(tmp_path)
    assert found.state == "no-sprawl-toml"
    assert found.available
    assert found.module_of("src/proofs/a.py") == "unassigned"
    assert found.module_of("README.md") == "unassigned"


def test_sprawl_toml_maps_paths_and_test_globs(tmp_path: Path) -> None:
    _ = (tmp_path / "agent-practice-sprawl.toml").write_text(GROWTH)
    found = modules.load_modules(tmp_path)
    assert found.state == "sprawl-toml"
    assert found.module_of("src/proofs/a.py") == "proofs"
    assert found.module_of("src/core/a.py") == "unassigned"
    assert found.test_globs == ("checks/**",)


def test_current_sprawl_toml_maps_paths_and_test_globs(tmp_path: Path) -> None:
    _ = (tmp_path / "sprawl.toml").write_text(GROWTH)
    found = modules.load_modules(tmp_path)
    assert found.state == "sprawl-toml"
    assert found.module_of("src/proofs/a.py") == "proofs"
    assert found.test_globs == ("checks/**",)


def test_old_growth_toml_still_maps_paths(tmp_path: Path) -> None:
    """Decision 42: a repo not yet renamed keeps its modules."""
    _ = (tmp_path / "growth.toml").write_text(GROWTH)
    found = modules.load_modules(tmp_path)
    assert found.state == "sprawl-toml"
    assert found.module_of("src/proofs/a.py") == "proofs"


def test_bad_sprawl_toml_is_unavailable(tmp_path: Path) -> None:
    _ = (tmp_path / "agent-practice-sprawl.toml").write_text("[[module]]\nname = 'x'\n")
    found = modules.load_modules(tmp_path)
    assert found.state == "unavailable"
    assert not found.available
    assert "budget_lines" in found.reason


def test_unreadable_agent_practice_sprawl_toml_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "agent-practice-sprawl.toml"
    _ = path.write_text(GROWTH)
    monkeypatch.setattr(sprawl_api, "load_config", lambda _root, _path: "unreadable")
    found = modules.load_modules(tmp_path)
    assert found.state == "unavailable"
    assert "unreadable" in found.reason


def test_agent_practice_sprawl_not_found_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = (tmp_path / "agent-practice-sprawl.toml").write_text(GROWTH)
    monkeypatch.setattr(sprawl_api, "sprawl_command", lambda: None)
    found = modules.load_modules(tmp_path)
    assert found.state == "unavailable"
    assert "agent-practice-sprawl" in found.reason


def test_load_modules_caches_one_config_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Multiple module lookups do not launch the parser for every path."""
    _ = (tmp_path / "agent-practice-sprawl.toml").write_text(GROWTH)
    loaded = sprawl_api.SprawlConfig(
        tests=("checks/**",),
        modules=(sprawl_api.SprawlModule("proofs", ("src/proofs/**",)),),
    )
    calls = 0

    def read_once(_root: Path, _path: Path) -> sprawl_api.SprawlConfig:
        nonlocal calls
        calls += 1
        return loaded

    monkeypatch.setattr(sprawl_api, "load_config", read_once)
    first = modules.load_modules(tmp_path)
    second = modules.load_modules(tmp_path)
    assert first.module_of("src/proofs/one.py") == "proofs"
    assert second.module_of("src/proofs/two.py") == "proofs"
    assert calls == 1


@pytest.mark.parametrize(
    ("path", "path_module", "expected"),
    [
        ("tests/test_proofs.py", "unassigned", True),
        ("tests/test_proofs_more.py", "unassigned", True),
        ("tests/proofs_test.py", "unassigned", True),
        ("tests/proofs/test_x.py", "unassigned", True),
        ("test/test_proofs.py", "tests", True),
        ("checks/test_proofs.py", "unassigned", True),  # the [growth] tests glob
        ("tests/test_core.py", "unassigned", False),
        ("tests/test_proofsy.py", "unassigned", False),
        ("tests/conftest.py", "unassigned", False),
        ("src/test_proofs.py", "unassigned", False),  # not under a test folder
        ("tests/test_proofs.py", "core", False),  # another module owns it
    ],
)
def test_is_test_for(path: str, path_module: str, *, expected: bool) -> None:
    got = modules.is_test_for(
        path, "proofs", path_module=path_module, test_globs=("checks/**",)
    )
    assert got is expected


def test_is_test_for_hyphenated_module() -> None:
    assert modules.is_test_for(
        "tests/test_core_tests.py",
        "core-tests",
        path_module="unassigned",
        test_globs=(),
    )
