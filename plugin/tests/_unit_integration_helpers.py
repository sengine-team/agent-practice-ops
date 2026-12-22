"""Create isolated unit branches and inspect completed integrations."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    cli,
    hook,
    ledger,
    units,
)
from agent_ops.commands import make_runner
from agent_ops.declare import parse_short
from agent_ops.integration import ensure_integration, integration_branch
from agent_ops.runs import create_run

if TYPE_CHECKING:
    from pathlib import Path

NOW = 1_800_000_000.0
GIT = make_runner("git")

CORE_UNCHANGED = (
    "python3 -c \"import pathlib, sys; t = pathlib.Path('src/core/a.py')"
    ".read_text().strip(); print('core is', t); sys.exit(t != 'core')\""
)

# The consumer is listed before its producer, so plan order is not merge order.
PLAN = f"""# A plan

## Units

| id | title | modules | depends_on | skeleton | check |
|----|-------|---------|------------|----------|-------|
| c | Consumer | reports | a | no | `true` |
| a | Producer | core | - | no | `true` |
| b | Proofs | proofs | - | no | `{CORE_UNCHANGED}` |
| d | Dee | reports | b | no | `true` |

## Integrator paths

- pyproject.toml
"""

GROWTH = """[growth]
tests = ["tests/**"]

[[module]]
name = "core"
paths = ["src/core/**"]
budget_lines = 1000
reason = "core"

[[module]]
name = "proofs"
paths = ["src/proofs/**"]
budget_lines = 1000
reason = "proofs"

[[module]]
name = "reports"
paths = ["src/reports/**"]
budget_lines = 1000
reason = "reports"
"""


@dataclass(frozen=True)
class Setup:
    repo: Path
    run: str

    @property
    def folder(self) -> Path:
        found = units.units_dir(self.repo, self.run)
        assert found is not None
        return found

    @property
    def integration(self) -> str:
        return integration_branch(self.run)


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    empty = tmp_path / "gitconfig"
    _ = empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "test@example.invalid")
    for key in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "AGENT_RUNS_UNIT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def make_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    growth: str = GROWTH,
    branch: str = "main",
    plan: str = PLAN,
) -> Setup:
    """A committed repo whose plan is approved."""
    repo = tmp_path / "repo"
    files = {
        "docs/plans/x.md": plan,
        ".gitignore": ".worktrees/\n",
        "agent-practice-sprawl.toml": growth,
        "pyproject.toml": "[project]\n",
        "src/core/a.py": "core\n",
        "src/proofs/p.py": "proofs\n",
        "src/reports/r.py": "reports\n",
    }
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / name).write_text(text)
    _ = git(repo, "init", "-q", "-b", branch)
    _ = git(repo, "add", "-A")
    _ = git(repo, "commit", "-q", "-m", "init")
    run = parse_short("8h parallel job", NOW)
    create_run(run)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    assert cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo)) == 0
    found = units.load_units(repo, run.id)
    assert found is not None
    assert units.record_approval(repo, run.id, units.approve_phrase(found), NOW)
    return Setup(repo.resolve(), run.id)


def tree_of(setup: Setup, unit: str) -> Path:
    return setup.repo / ".worktrees" / f"run-{setup.run}-{unit}"


def work(setup: Setup, unit: str, files: dict[str, str]) -> str:
    """Commit ``files`` on the unit's branch, started at the integration tip."""
    tip = ensure_integration(setup.repo, setup.run, GIT).tip
    branch = f"run/{setup.run}/{unit}"
    tree = tree_of(setup, unit)
    _ = git(setup.repo, "worktree", "add", "-q", "-b", branch, str(tree), tip)
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (tree / name).write_text(text)
    _ = git(tree, "add", "-A")
    _ = git(tree, "commit", "-q", "-m", f"unit {unit}")
    return branch


def finish(setup: Setup, unit: str) -> None:
    """What `agent-ops units done` leaves: a record and the done status."""
    approval = units.load_approval(setup.run)
    assert approval is not None
    row = next(u for u in approval.units.units if u.id == unit)
    units.record_done(setup.run, unit, row.check, NOW)
    assert units.set_status(setup.repo, setup.run, unit, "done")


def status_of(setup: Setup, unit: str) -> str:
    found = units.load_units(setup.repo, setup.run)
    assert found is not None
    return next(u.status for u in found.units if u.id == unit)


def entries(setup: Setup, kind: str) -> list[ledger.Entry]:
    return [entry for entry in ledger.read(setup.folder) if entry.kind == kind]


def subjects(setup: Setup) -> list[str]:
    """Merge subjects on the integration branch, oldest first."""
    found = git(
        setup.repo,
        "log",
        "--first-parent",
        "--format=%s",
        "--reverse",
        setup.integration,
    )
    return [line for line in found.splitlines() if line.startswith("agent-ops:")]
