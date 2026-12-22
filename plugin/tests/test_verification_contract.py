"""Acceptance contracts are validated before checks can run."""

from pathlib import Path

import pytest
from agent_ops.cli import main
from agent_ops.verification_contract import parse_contract

_PLAN = """# Demo

## Units

| title | id |
| --- | --- |
| Parse | `v1` |

## Acceptance contract

```toml
[[unit]]
id = "v1"
title = "Parse"
{checks}
```
"""
_CHECKS = """
[[unit.check]]
kind = "path"
path = "plugin/scripts/agent-ops"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_verification_contract.py::test_all_kinds"

[[unit.check]]
kind = "cli"
argv = ["plugin/scripts/agent-ops", "plan", "--help"]
expect = "lint"
exit = 0

[[unit.check]]
kind = "live"
argv = ["agent-ops", "brief", "list"]
expect = "open"

[[unit.check]]
kind = "manual"
reviewer = "expert"
"""


def test_all_kinds() -> None:
    units = parse_contract(_PLAN.format(checks=_CHECKS))
    assert units is not None
    (unit,) = units
    assert unit.id == "v1"
    assert unit.title == "Parse"
    path, pytest_check, cli, live, manual = unit.checks
    assert path.kind == "path"
    assert path.path == "plugin/scripts/agent-ops"
    assert pytest_check.kind == "pytest"
    assert pytest_check.node.endswith("::test_all_kinds")
    assert cli.kind == "cli"
    assert cli.argv[-1] == "--help"
    assert cli.expect == "lint"
    assert live.kind == "live"
    assert live.exit == 0
    assert manual.kind == "manual"
    assert manual.reviewer == "expert"


def test_numbered_units() -> None:
    text = _PLAN.format(checks=_CHECKS).replace('id = "v1"', 'id = "1"')
    text = text.replace("| title | id |", "| Unit | Scope |").replace(
        "| Parse | `v1` |", "| 1. Parse | Verification |"
    )
    text = text.replace("## Units", "## Work units and budgets").replace(
        'title = "Parse"', ""
    )
    units = parse_contract(text)
    assert units is not None
    assert units[0].id == "1"


@pytest.mark.parametrize(
    ("checks", "message"),
    [
        ("", "at least one table"),
        (_CHECKS + '\n[[unit]]\nid = "v1"\ntitle = "Duplicate"\n', "duplicate"),
        (
            _CHECKS.replace('["agent-ops", "brief", "list"]', '"agent-ops brief list"'),
            "argv",
        ),
        (
            _CHECKS.replace('"brief", "list"', '"consolidate", "--apply", "--help"'),
            "read-only",
        ),
        (
            _CHECKS.replace('"plugin/scripts/agent-ops"', '"../outside"', 1),
            "checkout-relative",
        ),
        (
            _CHECKS.replace('["plugin/scripts/agent-ops",', '["agent-ops",'),
            "cli argv must use plugin/scripts/agent-ops",
        ),
        (_CHECKS.replace("::test_all_kinds", ""), "node must name a pytest test"),
        (_CHECKS.replace("exit = 0", "exit = true"), "integer"),
    ],
)
def test_invalid_checks(checks: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_contract(_PLAN.format(checks=checks))


def test_duplicate_table_id() -> None:
    text = _PLAN.format(checks=_CHECKS).replace(
        "## Acceptance contract", "| Another | v1 |\n\n## Acceptance contract"
    )
    with pytest.raises(ValueError, match="duplicate unit ID"):
        parse_contract(text)


def test_ignores_fenced_examples() -> None:
    assert (
        parse_contract("~~~~markdown\n" + _PLAN.format(checks=_CHECKS) + "\n~~~~")
        is None
    )


def test_lint_exit_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "plan.md"
    argv = ["plan", "lint", path.name]
    text = _PLAN.format(checks=_CHECKS)
    path.write_text(text, encoding="utf-8")
    assert main(argv, cwd=str(tmp_path)) == 0
    path.write_text(text.replace('id = "v1"', 'id = "v2"'), encoding="utf-8")
    assert main(argv, cwd=str(tmp_path)) == 2
    assert "missing: v1; extra: v2" in capsys.readouterr().err
    path.write_text("# Legacy plan", encoding="utf-8")
    assert main(argv, cwd=str(tmp_path)) == 2
    assert "no acceptance contract" in capsys.readouterr().err
