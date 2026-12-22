"""Tests for claims, leases and the scope gate (plan 2b, task 2)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agent_ops import (
    claims,
    cli,
    hook,
    ledger,
    paths,
    units,
)
from agent_ops.commands import make_runner
from agent_ops.declare import parse_short
from agent_ops.runs import create_run

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    import pytest

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "scripts"
HOOK = PLUGIN / "hooks" / "common" / "hook.py"
NOW = 1_800_000_000.0
TTL = 1200
GIT = make_runner("git")

PLAN = """# A plan

## Units

| id | title | modules | depends_on | skeleton | check |
|----|-------|---------|------------|----------|-------|
| a | Core | core | - | no | `true` |
| b | Proofs | proofs | - | no | `true` |
| c | Reports | reports | - | no | `true` |
| d | Dee | dee | - | no | `true` |
| e | Eee | eee | - | no | `true` |
| f | Eff | eff | a | no | `true` |

## Integrator paths

- pyproject.toml
"""

SKELETON_PLAN = """# A plan

## Units

| id | title | modules | depends_on | skeleton | check |
|----|-------|---------|------------|----------|-------|
| s | Skeleton | core | - | yes | `true` |
| b | Proofs | proofs | - | no | `true` |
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

[[module]]
name = "dee"
paths = ["src/dee/**"]
budget_lines = 1000
reason = "dee"

[[module]]
name = "eee"
paths = ["src/eee/**"]
budget_lines = 1000
reason = "eee"

[[module]]
name = "eff"
paths = ["src/eff/**"]
budget_lines = 1000
reason = "eff"
"""

SCOPE_B = (
    "Outside unit b (modules: proofs). Note what you need in the ledger with "
    "`agent-ops need`, or ask the integrator."
)


def plan_with_config_writes(*, unit_b: str = "", integrator: str = "") -> str:
    """Add optional unit and integrator configuration grants to ``PLAN``."""
    lines: list[str] = []
    for line in PLAN.splitlines():
        if line.startswith("| id |"):
            lines.append(f"{line.removesuffix('|').rstrip()} | config_writes |")
        elif line.startswith("|----"):
            lines.append(f"{line.removesuffix('|').rstrip()}|---------------|")
        elif line.startswith("| "):
            grant = unit_b if line.startswith("| b |") and unit_b else "-"
            lines.append(f"{line.removesuffix('|').rstrip()} | {grant} |")
        else:
            lines.append(line)
    if integrator:
        lines.extend(["", "## Integrator config writes", "", f"- {integrator}"])
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class Setup:
    repo: Path
    run: str

    @property
    def folder(self) -> Path:
        found = units.units_dir(self.repo, self.run)
        assert found is not None
        return found


def isolate_claims_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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
    return tmp_path / "state"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def make_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan: str = PLAN,
    growth: str | None = GROWTH,
    guard: str | None = None,
) -> Setup:
    """A committed repo with a plan whose units are approved."""
    repo = tmp_path / "repo"
    files = {
        "docs/plans/x.md": plan,
        ".gitignore": ".worktrees/\n",
        "src/core/a.py": "core\n",
        "src/proofs/p.py": "proofs\n",
        "src/proofs/ruff.toml": "[lint]\n",
        "pyproject.toml": "[project]\n",
    }
    if growth is not None:
        files["agent-practice-sprawl.toml"] = growth
    if guard is not None:
        files["agent-ops-guard.toml"] = guard
        files["src/proofs/guarded.txt"] = "guarded\n"
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / name).write_text(text)
    _ = git(repo, "init", "-q", "-b", "main")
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


def worktree(setup: Setup, name: str) -> Path:
    path = setup.repo / ".worktrees" / f"run-{setup.run}-{name}"
    _ = git(
        setup.repo, "worktree", "add", "-q", "-b", f"run/{setup.run}/{name}", str(path)
    )
    return path


def head(path: Path) -> str:
    return git(path, "rev-parse", "HEAD")


def tree_with_commit(setup: Setup, name: str) -> Path:
    """A worktree on its own branch with one commit the main branch lacks."""
    tree = worktree(setup, name)
    _ = (tree / "src" / "core" / f"{name}.py").write_text(f"{name}\n")
    _ = git(tree, "add", "-A")
    _ = git(tree, "commit", "-q", "-m", name)
    return tree


def payload(
    event: str,
    cwd: Path,
    session: str,
    *,
    tool: str = "",
    tool_input: Mapping[str, object] | None = None,
) -> dict[str, object]:
    data: dict[str, object] = {
        "session_id": session,
        "cwd": str(cwd),
        "hook_event_name": event,
        "prompt_id": "p1",
    }
    if tool:
        data["tool_name"] = tool
        data["tool_input"] = dict(tool_input or {})
    if event == "PostToolUse":
        data["tool_response"] = {"stdout": "", "stderr": ""}
    return data


def send(
    setup: Setup,
    event: str,
    cwd: Path,
    session: str,
    *,
    at: float,
    unit: str = "",
    tool: str = "",
    tool_input: Mapping[str, object] | None = None,
) -> str:
    environ = {"AGENT_RUNS_RUN_ID": setup.run}
    if unit:
        environ["AGENT_RUNS_UNIT"] = unit
    return hook.handle(
        "claude",
        event,
        payload(event, cwd, session, tool=tool, tool_input=tool_input),
        environ=environ,
        now=at,
        runner=lambda _command: None,
    )


def write(
    setup: Setup, cwd: Path, session: str, target: Path, *, at: float, unit: str = ""
) -> str:
    return send(
        setup,
        "PreToolUse",
        cwd,
        session,
        at=at,
        unit=unit,
        tool="Write",
        tool_input={"file_path": str(target), "content": "x"},
    )


def shell(
    setup: Setup,
    event: str,
    cwd: Path,
    session: str,
    command: str,
    *,
    at: float,
    unit: str = "",
) -> str:
    return send(
        setup,
        event,
        cwd,
        session,
        at=at,
        unit=unit,
        tool="Bash",
        tool_input={"command": command},
    )


def reason(reply: str) -> str:
    assert reply, "expected a deny"
    data = cast("dict[str, dict[str, str]]", json.loads(reply))
    assert data["hookSpecificOutput"]["permissionDecision"] == "deny"
    return data["hookSpecificOutput"]["permissionDecisionReason"]


def entries(setup: Setup, kind: str) -> list[ledger.Entry]:
    return [entry for entry in ledger.read(setup.folder) if entry.kind == kind]


def events(kind: str) -> list[dict[str, object]]:
    path = paths.events_file()
    lines = path.read_text().splitlines() if path.exists() else []
    found = [cast("dict[str, object]", json.loads(line)) for line in lines]
    return [event for event in found if event["kind"] == kind]


def status_of(setup: Setup, unit: str) -> str:
    found = units.load_units(setup.repo, setup.run)
    assert found is not None
    return next(u.status for u in found.units if u.id == unit)


def take(
    setup: Setup, unit: str, holder: str, at: float, *, tree: str = ""
) -> claims.Claim | str:
    return claims.claim(
        setup.repo,
        setup.run,
        unit,
        holder,
        tree or f"/wt/{holder}",
        f"run/{setup.run}/{unit}",
        at,
        base="0" * 40,
    )


def start_together(
    commands: Sequence[Sequence[str]], inputs: Sequence[str], env: Mapping[str, str]
) -> list[str]:
    """Start real processes, then release them at once through stdin."""
    procs = [
        subprocess.Popen(
            list(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=dict(env),
        )
        for command in commands
    ]
    for proc, text in zip(procs, inputs, strict=True):
        assert proc.stdin is not None
        _ = proc.stdin.write(text)
        proc.stdin.close()
    outputs: list[str] = []
    for proc in procs:
        assert proc.stdout is not None
        assert proc.stderr is not None
        out = proc.stdout.read()
        err = proc.stderr.read()
        assert proc.wait(timeout=30) == 0, err
        assert not err, err
        outputs.append(out.strip())
    return outputs


def shell_runner(
    setup: Setup, tree: Path, *, session: str = "w1"
) -> Callable[[str, float], str]:
    def run_shell(command: str, at: float) -> str:
        pre = shell(setup, "PreToolUse", tree, session, command, at=at)
        if pre:
            return pre
        _ = subprocess.run(command, shell=True, cwd=tree, check=True)
        return shell(setup, "PostToolUse", tree, session, command, at=at + 0.5)

    return run_shell
