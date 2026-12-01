"""Tests for finding sprawl and mapping paths to modules (plan 2b, task 2)."""

from __future__ import annotations

import importlib
import inspect
import sys
from pathlib import Path

import pytest
from agent_runs import modules

PLUGIN = Path(__file__).resolve().parents[1]
SIBLING = PLUGIN.parent / "sprawl" / "scripts"

GROWTH = """[growth]
tests = ["checks/**"]

[[module]]
name = "proofs"
paths = ["src/proofs/**"]
budget_lines = 1000
reason = "proofs"
"""


def test_sprawl_contract_signatures() -> None:
    """Pins what agent-runs calls in the real sprawl (ruling R1)."""
    found = modules.sprawl_scripts({})
    assert found == SIBLING.resolve()
    lib = str(found / "lib")
    if lib not in sys.path:
        sys.path.append(lib)
    config = importlib.import_module("sprawl.config")
    lines = importlib.import_module("sprawl.lines")
    load = inspect.signature(config.load_config)
    assert list(load.parameters) == ["root"]
    assert str(load.parameters["root"].annotation) == "Path"
    assert str(load.return_annotation) == "Config"
    assert issubclass(config.ConfigError, Exception)
    parse = inspect.signature(config.parse_config)
    assert list(parse.parameters) == ["text"]
    assert str(parse.parameters["text"].annotation) == "str"
    assert str(parse.return_annotation) == "Config"
    module_of = inspect.signature(lines.module_of)
    assert list(module_of.parameters) == ["cfg", "path"]
    assert str(module_of.parameters["cfg"].annotation) == "Config"
    assert str(module_of.parameters["path"].annotation) == "str"
    assert str(module_of.return_annotation) == "str"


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


def test_old_growth_toml_still_maps_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Decision 42: a repo not yet renamed keeps its modules, with sprawl's note."""
    _ = (tmp_path / "growth.toml").write_text(GROWTH)
    found = modules.load_modules(tmp_path)
    assert found.state == "sprawl-toml"
    assert found.module_of("src/proofs/a.py") == "proofs"
    assert "growth.toml is the old name" in capsys.readouterr().err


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

    def unreadable(_self: Path, *, encoding: str) -> str:
        raise OSError("unreadable")

    monkeypatch.setattr(modules.Path, "read_text", unreadable)
    found = modules.load_modules(tmp_path)
    assert found.state == "unavailable"
    assert "unreadable" in found.reason


def test_sprawl_not_found_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = (tmp_path / "agent-practice-sprawl.toml").write_text(GROWTH)
    monkeypatch.setattr(modules, "sprawl_scripts", lambda _environ: None)
    found = modules.load_modules(tmp_path)
    assert found.state == "unavailable"
    assert "sprawl" in found.reason


def test_env_names_sprawl_first(tmp_path: Path) -> None:
    scripts = tmp_path / "gc" / "scripts"
    (scripts / "lib" / "sprawl").mkdir(parents=True)
    _ = (scripts / "lib" / "sprawl" / "__init__.py").write_text("")
    environ = {modules.ENV_SCRIPTS: str(scripts)}
    assert modules.sprawl_scripts(environ) == scripts.resolve()
    missing = {modules.ENV_SCRIPTS: str(tmp_path / "nowhere")}
    assert modules.sprawl_scripts(missing) == SIBLING.resolve()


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
