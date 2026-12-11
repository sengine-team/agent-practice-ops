"""Tests for claims, leases and the scope gate (plan 2b, task 2)."""

from __future__ import annotations

import fcntl
import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_ops import (
    claims,
    cli,
    gitrun,
    hook,
    integration,
    ledger,
    modules,
    paths,
    scope_gate,
    units,
)
from agent_ops.commands import make_runner
from agent_ops.declare import parse_short
from agent_ops.runs import create_run, locked_run

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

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


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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


# ---------------------------------------------------------- exclusive claims


def test_exclusive_create_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two worker sessions claim unit a in the same second: one wins, and
    the other is denied with the reason for its assigned unit."""
    setup = make_run(tmp_path, monkeypatch)
    trees = [worktree(setup, "a"), worktree(setup, "a-twin")]
    env = {
        **os.environ,
        "AGENT_RUNS_HOOK_HOST": "claude",
        "AGENT_RUNS_RUN_ID": setup.run,
        "AGENT_RUNS_UNIT": "a",
    }
    inputs = [
        json.dumps(
            payload(
                "PreToolUse",
                tree,
                f"worker-{index}",
                tool="Write",
                tool_input={"file_path": str(tree / "src/core/x.py"), "content": "x"},
            )
        )
        for index, tree in enumerate(trees)
    ]
    command = [sys.executable, str(HOOK), "PreToolUse"]
    replies = start_together([command, command], inputs, env)
    assert sorted(bool(reply) for reply in replies) == [False, True]
    text = reason(next(reply for reply in replies if reply))
    assert "unit a cannot be claimed" in text
    assert "another session holds it" in text
    assert "Try unit" not in text
    assert len(entries(setup, "claim")) == 1
    assert status_of(setup, "a") == "claimed"
    assert not events("hook-error")


def test_takeover_after_ttl_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first = take(setup, "a", "s1", NOW)
    assert isinstance(first, claims.Claim)
    assert first.ttl_s == TTL
    assert (setup.folder / "claims" / "a.json").is_file()
    assert take(setup, "a", "s2", NOW + TTL) == "taken"  # not yet expired
    assert not claims.expired(first, NOW + TTL)
    assert claims.expired(first, NOW + TTL + 1)
    second = take(setup, "a", "s2", NOW + TTL + 1)
    assert isinstance(second, claims.Claim)
    assert second.holder == "s2"
    taken = entries(setup, "takeover")
    assert len(taken) == 1
    assert taken[0].fields["unit"] == "a"
    assert taken[0].fields["previous"] == "s1"
    assert taken[0].fields["holder"] == "s2"
    assert not claims.renew(setup.repo, setup.run, "a", "s1", NOW + TTL + 2)
    assert not claims.release(setup.repo, setup.run, "a", "s1", NOW + TTL + 2)
    assert status_of(setup, "a") == "claimed"
    leftovers = sorted(p.name for p in (setup.folder / "claims").iterdir())
    assert leftovers == ["a.json"]


def test_two_processes_claim_a_fresh_unit_one_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim race itself, with no hook and no run lock around it: two
    processes call claims.claim for the same free unit at once. The claims
    flock and the O_EXCL create let exactly one win; the other is told
    the unit is taken, and another unit is still free to try."""
    setup = make_run(tmp_path, monkeypatch)
    script = (
        "import sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "from pathlib import Path\n"
        "from agent_ops import claims\n"
        "holder = sys.stdin.read().strip()\n"
        "got = claims.claim(Path(sys.argv[1]), sys.argv[2], 'b', holder,\n"
        "    '/wt/' + holder, 'run/x/b', float(sys.argv[3]), base='0' * 40)\n"
        "print(got if isinstance(got, str) else 'won:' + got.holder)\n"
    )
    command = [sys.executable, "-c", script, str(setup.repo), setup.run, str(NOW)]
    for _ in range(3):  # the race is real, so run it a few times
        claims_dir = setup.folder / "claims"
        for leftover in claims_dir.glob("*.json") if claims_dir.is_dir() else []:
            leftover.unlink()
        _ = units.set_status(setup.repo, setup.run, "b", "todo")
        results = start_together([command] * 2, ["p1\n", "p2\n"], {**os.environ})
        winners = [r for r in results if r.startswith("won:")]
        assert len(winners) == 1, results
        assert [r for r in results if not r.startswith("won:")] == ["taken"]
        assert claims.holder_of(setup.repo, setup.run, "b") == winners[0][4:]
    assert "b" not in claims.next_claimable(setup.repo, setup.run, NOW)
    assert claims.next_claimable(setup.repo, setup.run, NOW)[0] == "a"


def test_three_takers_one_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert isinstance(take(setup, "a", "old", NOW), claims.Claim)
    script = (
        "import sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "from pathlib import Path\n"
        "from agent_ops import claims\n"
        "holder = sys.stdin.read().strip()\n"
        "got = claims.claim(Path(sys.argv[1]), sys.argv[2], 'a', holder,\n"
        "    '/wt/' + holder, 'run/x/a', float(sys.argv[3]), base='0' * 40)\n"
        "print(got if isinstance(got, str) else 'won:' + got.holder)\n"
    )
    command = [
        sys.executable,
        "-c",
        script,
        str(setup.repo),
        setup.run,
        str(NOW + TTL + 100),
    ]
    results = start_together([command] * 3, ["t1\n", "t2\n", "t3\n"], {**os.environ})
    winners = [r for r in results if r.startswith("won:")]
    assert len(winners) == 1, results
    assert sorted(r for r in results if not r.startswith("won:")) == ["taken", "taken"]
    taken = entries(setup, "takeover")
    assert len(taken) == 1
    assert f"won:{taken[0].fields['holder']}" == winners[0]
    held = claims.held_by(setup.repo, setup.run, winners[0].removeprefix("won:"))
    assert held is not None
    assert held.unit == "a"


# ---------------------------------------------------------------- the cap


def test_workers_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    for index, unit in enumerate("abcd"):
        assert isinstance(take(setup, unit, f"s{index}", NOW), claims.Claim)
    assert take(setup, "e", "s4", NOW) == "workers"
    assert claims.next_claimable(setup.repo, setup.run, NOW) == []
    tree = worktree(setup, "e")
    text = reason(write(setup, tree, "s4", tree / "src/x.py", at=NOW, unit="e"))
    assert "most a run allows" in text
    assert "agent-ops claim " not in text
    assert claims.release(setup.repo, setup.run, "a", "s0", NOW)
    assert claims.next_claimable(setup.repo, setup.run, NOW, worktree=str(tree)) == [
        "e"
    ]
    assert status_of(setup, "a") == "todo"
    assert isinstance(take(setup, "e", "s4", NOW), claims.Claim)
    assert take(setup, "a", "s5", NOW) == "workers"
    # An expired claim no longer counts toward the cap.
    assert isinstance(take(setup, "a", "s5", NOW + TTL + 1), claims.Claim)


def test_claim_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert take(setup, "f", "s1", NOW) == "deps"
    assert take(setup, "zz", "s1", NOW) == "unknown"
    assert isinstance(take(setup, "b", "s1", NOW, tree="/wt/one"), claims.Claim)
    assert take(setup, "c", "s2", NOW, tree="/wt/one") == "worktree"
    again = take(setup, "b", "s1", NOW + 5, tree="/wt/one")
    assert isinstance(again, claims.Claim)  # the holder may claim again
    assert len(entries(setup, "claim")) == 1


def test_skeleton_blocks_other_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, plan=SKELETON_PLAN)
    assert take(setup, "b", "s1", NOW) == "skeleton"
    assert claims.next_claimable(setup.repo, setup.run, NOW) == ["s"]


def finish(setup: Setup, unit: str) -> None:
    """What `agent-ops units done` leaves: a record and the done status."""
    approval = units.load_approval(setup.run)
    assert approval is not None
    row = next(u for u in approval.units.units if u.id == unit)
    units.record_done(setup.run, unit, row.check, NOW)
    assert units.set_status(setup.repo, setup.run, unit, "done")


def merged_entry(setup: Setup, unit: str, commit: str) -> None:
    ledger.append(setup.folder, ledger.MERGED, NOW, unit=unit, commit=commit)


def test_a_dependency_counts_only_once_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Done is not enough: f's branch starts at the integration tip, so a's
    code must be merged there before f can be claimed."""
    setup = make_run(tmp_path, monkeypatch)
    assert isinstance(take(setup, "a", "s1", NOW), claims.Claim)
    finish(setup, "a")
    assert take(setup, "f", "s2", NOW) == "deps"
    assert claims.why_not(setup.repo, setup.run, "f", NOW) == "deps"
    assert "f" not in claims.next_claimable(setup.repo, setup.run, NOW)
    text = claims.refusal_text(setup.run, "f", "deps")
    assert "merged" in text
    assert "agent-ops integrate" in text
    # A merged entry whose commit is not on the integration branch is no merge.
    tip = integration.ensure_integration(setup.repo, setup.run, GIT).tip
    side = tree_with_commit(setup, "side")
    merged_entry(setup, "a", head(side))
    assert take(setup, "f", "s2", NOW) == "deps"
    merged_entry(setup, "a", tip)
    assert claims.why_not(setup.repo, setup.run, "f", NOW) is None
    assert isinstance(take(setup, "f", "s2", NOW), claims.Claim)


def test_skeleton_done_but_unmerged_keeps_the_rest_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, plan=SKELETON_PLAN)
    assert isinstance(take(setup, "s", "s1", NOW), claims.Claim)
    finish(setup, "s")
    assert take(setup, "b", "s2", NOW + 2) == "skeleton"
    assert "merged" in claims.refusal_text(setup.run, "b", "skeleton")
    tip = integration.ensure_integration(setup.repo, setup.run, GIT).tip
    merged_entry(setup, "s", tip)
    assert isinstance(take(setup, "b", "s2", NOW + 2), claims.Claim)


def test_claim_refused_before_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    units.approval_path(setup.run).unlink()
    assert take(setup, "a", "s1", NOW) == "unapproved"


# ------------------------------------------------------------ the hook claim


def test_refused_hook_claim_allows_reads_and_the_claim_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "f")
    text = reason(write(setup, tree, "w1", tree / "src/x.py", at=NOW + 1, unit="f"))
    assert "unit f cannot be claimed" in text
    assert "depends on" in text
    assert "Try unit" not in text
    read = send(
        setup,
        "PreToolUse",
        tree,
        "w1",
        at=NOW + 2,
        unit="f",
        tool="Read",
        tool_input={"file_path": str(tree / "agent-practice-sprawl.toml")},
    )
    assert read == ""
    pre = send(
        setup,
        "PreToolUse",
        tree,
        "w1",
        at=NOW + 3,
        unit="f",
        tool="Bash",
        tool_input={"command": "agent-ops claim a"},
    )
    assert pre == ""
    assert not entries(setup, "claim")


def test_renew_once_a_minute_and_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    assert (
        write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 1, unit="b") == ""
    )
    held = claims.held_by(setup.repo, setup.run, "w1")
    assert held is not None
    assert held.unit == "b"
    assert held.worktree == str(tree)
    assert held.branch == f"run/{setup.run}/b"
    assert held.base == head(tree)
    assert held.renewed == NOW + 1
    _ = send(setup, "Stop", tree, "w1", at=NOW + 30, unit="b")
    renewed = claims.held_by(setup.repo, setup.run, "w1")
    assert renewed is not None
    assert renewed.renewed == NOW + 1  # less than a minute later
    _ = send(setup, "Stop", tree, "w1", at=NOW + 62, unit="b")
    renewed = claims.held_by(setup.repo, setup.run, "w1")
    assert renewed is not None
    assert renewed.renewed == NOW + 62
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w1")
    assert cli.main(["release"], now=NOW + 70, cwd=str(tree)) == 0
    assert claims.held_by(setup.repo, setup.run, "w1") is None
    assert status_of(setup, "b") == "todo"
    assert len(entries(setup, "release")) == 1
    # After the release the session is in no claimed unit: it may read and
    # run agent-ops, but not write, and it does not claim its unit again.
    text = reason(
        write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 80, unit="b")
    )
    assert "no longer holds unit b" in text
    assert "its claim was released" in text
    assert "agent-ops claim" in text
    read = send(
        setup,
        "PreToolUse",
        tree,
        "w1",
        at=NOW + 81,
        unit="b",
        tool="Read",
        tool_input={"file_path": str(tree / "agent-practice-sprawl.toml")},
    )
    assert read == ""
    assert shell(setup, "PreToolUse", tree, "w1", "agent-ops status", at=NOW + 82) == ""
    assert claims.held_by(setup.repo, setup.run, "w1") is None


def test_cli_claim_picks_first_claimable_and_need_appends(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "any")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w9")
    assert cli.main(["claim"], now=NOW, cwd=str(tree)) == 0
    held = claims.held_by(setup.repo, setup.run, "w9")
    assert held is not None
    assert held.unit == "a"
    assert "Unit a" in capsys.readouterr().out
    assert cli.main(["claim", "b"], now=NOW, cwd=str(tree)) == 1
    assert "worktree" in capsys.readouterr().err
    assert (
        cli.main(["need", "a", "helper", "in", "proofs"], now=NOW, cwd=str(tree)) == 0
    )
    needs = entries(setup, "need")
    assert len(needs) == 1
    assert needs[0].fields == {
        "session": "w9",
        "unit": "a",
        "text": "a helper in proofs",
    }
    # A hook call while it holds a; after the release its writes are denied,
    # and AGENT_RUNS_UNIT=c is never claimed on its own.
    assert write(setup, tree, "w9", tree / "src/core/x.py", at=NOW + 1, unit="c") == ""
    assert cli.main(["release"], now=NOW + 2, cwd=str(tree)) == 0
    text = reason(
        write(setup, tree, "w9", tree / "src/core/x.py", at=NOW + 3, unit="c")
    )
    assert "no longer holds unit a" in text
    assert claims.held_by(setup.repo, setup.run, "w9") is None
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert cli.main(["claim"], now=NOW, cwd=str(tree)) == 1
    assert "which session" in capsys.readouterr().err


def test_restore_derives_claimed_from_claim_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert isinstance(take(setup, "a", "s1", NOW), claims.Claim)
    assert units.set_status(setup.repo, setup.run, "a", "todo")
    assert units.set_status(setup.repo, setup.run, "c", "claimed")  # by hand
    assert cli.main(["units", "restore"], now=NOW + 1, cwd=str(setup.repo)) == 0
    assert status_of(setup, "a") == "claimed"
    assert status_of(setup, "c") == "todo"
    assert claims.next_claimable(setup.repo, setup.run, NOW + 1) == ["b", "c", "d", "e"]


# --------------------------------------------------------------- the scope


def test_write_outside_modules_denied_tests_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")

    def attempt(target: Path, at: float) -> str:
        return write(setup, tree, "w1", target, at=at, unit="b")

    assert attempt(tree / "src/proofs/new/x.py", NOW + 1) == ""
    assert reason(attempt(tree / "src/core/a.py", NOW + 2)) == SCOPE_B
    assert attempt(tree / "tests/test_proofs.py", NOW + 3) == ""
    assert attempt(tree / "tests/proofs/test_x.py", NOW + 4) == ""
    assert reason(attempt(tree / "tests/test_core.py", NOW + 5)) == SCOPE_B
    assert attempt(tree / ".superpowers/notes.md", NOW + 6) == ""
    assert attempt(tmp_path / "scratch" / "notes.txt", NOW + 7) == ""
    # Another worktree of the same repo is outside the unit too.
    assert reason(attempt(setup.repo / "src/proofs/p.py", NOW + 8)) == SCOPE_B
    patch = send(
        setup,
        "PreToolUse",
        tree,
        "w1",
        at=NOW + 9,
        unit="b",
        tool="Edit",
        tool_input={
            "file_path": "src/reports/r.py",
            "old_string": "",
            "new_string": "x",
        },
    )
    assert reason(patch) == SCOPE_B


def test_integrator_paths_only_integrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(
        tmp_path, monkeypatch, plan=plan_with_config_writes(integrator="pyproject.toml")
    )
    found = modules.load_modules(setup.repo)
    approved = units.load_units(setup.repo, setup.run)
    assert approved is not None
    unit_b = next(u for u in approved.units if u.id == "b")
    shared = ["pyproject.toml"]
    assert not claims.in_scope("pyproject.toml", unit_b, found, shared, False)
    assert claims.in_scope("pyproject.toml", unit_b, found, shared, True)
    assert claims.in_scope("src/proofs/p.py", unit_b, found, shared, False)
    assert not claims.in_scope("src/core/a.py", unit_b, found, shared, True)

    tree = worktree(setup, "b")
    worker = write(setup, tree, "w1", tree / "pyproject.toml", at=NOW + 1, unit="b")
    assert "protected configuration" in reason(worker)
    main = setup.repo / "pyproject.toml"
    text = reason(write(setup, setup.repo, "integ", main, at=NOW + 2))
    assert "protected configuration" in text
    assert write(setup, setup.repo, "integ", setup.repo / "src/x.py", at=NOW + 3) == ""
    with locked_run(setup.run) as run:
        assert run is not None
        run.integrator_session = "integ"
    assert write(setup, setup.repo, "integ", main, at=NOW + 4) == ""


@pytest.mark.parametrize(
    ("guard", "target"),
    [
        (None, "src/proofs/ruff.toml"),
        ('protected = ["src/proofs/*.txt"]', "src/proofs/guarded.txt"),
        ("protected = []", "src/proofs/ruff.toml"),
    ],
)
def test_protected_write_requires_exact_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guard: str | None, target: str
) -> None:
    setup = make_run(tmp_path, monkeypatch, guard=guard)
    tree = worktree(setup, "b")
    denied = reason(write(setup, tree, "w1", tree / target, at=NOW + 1, unit="b"))
    assert "protected configuration" in denied
    assert target in denied


def test_protected_configuration_exact_unit_grant_allows_only_that_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(
        tmp_path,
        monkeypatch,
        plan=plan_with_config_writes(unit_b="src/proofs/ruff.toml, src/core/ruff.toml"),
    )
    tree = worktree(setup, "b")

    assert (
        write(
            setup,
            tree,
            "w1",
            tree / "src/proofs/ruff.toml",
            at=NOW + 1,
            unit="b",
        )
        == ""
    )
    for target in (tree / "src/core/ruff.toml", setup.repo / "src/proofs/ruff.toml"):
        command = shlex.join(["touch", str(target)])
        assert reason(shell(setup, "PreToolUse", tree, "w1", command, at=NOW + 2))
    denied = reason(
        write(setup, tree, "w1", tree / "pyproject.toml", at=NOW + 2, unit="b")
    )
    assert "protected configuration" in denied


def test_protected_configuration_integrator_needs_its_exact_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    with locked_run(setup.run) as run:
        assert run is not None
        run.integrator_session = "integ"

    denied = reason(
        write(
            setup,
            setup.repo,
            "integ",
            setup.repo / "pyproject.toml",
            at=NOW + 1,
        )
    )

    assert "protected configuration" in denied


def test_protected_configuration_shell_path_denied_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    target = tree / "src/proofs/ruff.toml"
    command = "printf changed > src/proofs/ruff.toml"

    denied = reason(
        shell(setup, "PreToolUse", tree, "w1", command, at=NOW + 1, unit="b")
    )

    assert "protected configuration" in denied
    assert target.read_text() == "[lint]\n"


@pytest.mark.parametrize("stem", ["ruff", ".ruff"])
def test_hidden_shell_configuration_write_is_caught_by_git_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stem: str
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)

    command = f'folder=src/proofs; stem={stem}; printf changed > "$folder/$stem.toml"'
    assert run_shell(command, NOW + 2) == ""

    denied = reason(write(setup, tree, "w1", inside, at=NOW + 4))
    assert f"src/proofs/{stem}.toml" in denied
    if stem == ".ruff":
        assert run_shell("git clean -f -- src/proofs/.ruff.toml", NOW + 5) == ""
        assert write(setup, tree, "w1", inside, at=NOW + 7) == ""


def test_integrator_restores_a_hidden_protected_configuration_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    with locked_run(setup.run) as run:
        assert run is not None
        run.integrator_session = "integ"

    run_shell = _shell_runner(setup, setup.repo, session="integ")
    hidden = "printf changed > \"$(find . -name 'pyproject*')\""
    assert run_shell(hidden, NOW + 1) == ""
    denied = reason(
        write(setup, setup.repo, "integ", setup.repo / "src/x.py", at=NOW + 3)
    )
    assert "pyproject.toml" in denied
    assert run_shell("git checkout HEAD -- pyproject.toml", NOW + 4) == ""
    assert write(setup, setup.repo, "integ", setup.repo / "src/x.py", at=NOW + 6) == ""


def test_bash_redirect_out_of_scope_denied_next_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    base = head(tree)
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""

    run_shell = _shell_runner(setup, tree)
    command = (
        "echo changed > src/core/a.py && mkdir -p src/reports .superpowers && "
        "cp src/core/a.py src/reports/r.py && git add src/reports/r.py && "
        "echo ok > src/proofs/ok.py && echo note > .superpowers/n.md"
    )
    assert run_shell(command, NOW + 2) == ""
    text = reason(write(setup, tree, "w1", inside, at=NOW + 5))
    assert "src/core/a.py" in text
    assert "src/reports/r.py" in text
    assert "src/proofs/ok.py" not in text
    assert f"git checkout {base} -- <path>" in text
    assert events("out-of-scope")
    # Reads and restoring commands still run while the deny holds.
    assert run_shell("git checkout -- src/core/a.py", NOW + 6) == ""
    assert "src/reports/r.py" in reason(write(setup, tree, "w1", inside, at=NOW + 7))
    assert run_shell("git rm --cached -q src/reports/r.py", NOW + 8) == ""
    assert write(setup, tree, "w1", inside, at=NOW + 9) == ""

    # A committed change outside the unit is caught through the branch base.
    assert run_shell("echo again > src/core/a.py", NOW + 10) == ""
    _ = git(tree, "commit", "-qam", "wip")
    assert run_shell("git status", NOW + 11) == ""
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 12))
    assert run_shell(f"git checkout {base} -- src/core/a.py", NOW + 13) == ""
    assert write(setup, tree, "w1", inside, at=NOW + 14) == ""


def _shell_runner(
    setup: Setup, tree: Path, *, session: str = "w1"
) -> Callable[[str, float], str]:
    def run_shell(command: str, at: float) -> str:
        pre = shell(setup, "PreToolUse", tree, session, command, at=at)
        if pre:
            return pre
        _ = subprocess.run(command, shell=True, cwd=tree, check=True)
        return shell(setup, "PostToolUse", tree, session, command, at=at + 0.5)

    return run_shell


def test_untracked_out_of_scope_file_does_not_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)
    command = "mkdir -p .docgraph && echo sha > .docgraph/session-start-sha"
    assert run_shell(command, NOW + 2) == ""
    assert write(setup, tree, "w1", inside, at=NOW + 4) == ""
    assert not events("out-of-scope")


def test_staging_an_out_of_scope_file_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)
    assert run_shell("echo x > src/other.py", NOW + 2) == ""
    assert write(setup, tree, "w1", inside, at=NOW + 3) == ""
    assert run_shell("git add src/other.py", NOW + 4) == ""
    text = reason(write(setup, tree, "w1", inside, at=NOW + 6))
    assert "src/other.py" in text
    assert "git rm --cached" in text
    assert "git restore --staged --worktree" in text
    assert "rm <path>" not in text


def test_committing_an_out_of_scope_file_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)
    command = "echo x > src/other.py && git add src/other.py && git commit -qm wip"
    assert run_shell(command, NOW + 2) == ""
    assert "src/other.py" in reason(write(setup, tree, "w1", inside, at=NOW + 4))


def test_scope_unavailable_allows_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    # Broken after units init checked the module names.
    _ = (setup.repo / "agent-practice-sprawl.toml").write_text(
        "[[module]]\nname = 'x'\n"
    )
    tree = worktree(setup, "b")
    assert write(setup, tree, "w1", tree / "src/core/a.py", at=NOW + 1, unit="b") == ""
    found = events("scope-unavailable")
    assert found
    assert "budget_lines" in str(found[0]["reason"])
    # Shared files still belong to the integrator.
    assert reason(write(setup, tree, "w1", tree / "pyproject.toml", at=NOW + 2))


# ------------------------------------------------------- fix round 1 (review)


def test_renewing_an_expired_claim_needs_room_under_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    for index, unit in enumerate("abcd"):
        assert isinstance(take(setup, unit, f"s{index}", NOW), claims.Claim)
    late = NOW + TTL + 1
    for unit in "abce":
        assert isinstance(take(setup, unit, f"n{unit}", late), claims.Claim)
    # d expired and nobody took it over, but four other claims are live.
    assert not claims.renew(setup.repo, setup.run, "d", "s3", late + 1)
    assert claims.release(setup.repo, setup.run, "e", "ne", late + 2)
    assert claims.renew(setup.repo, setup.run, "d", "s3", late + 3)


def test_old_holder_told_after_takeover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first, second = worktree(setup, "b"), worktree(setup, "b-again")
    assert (
        write(setup, first, "w1", first / "src/proofs/n.py", at=NOW + 1, unit="b") == ""
    )
    late = NOW + 1 + TTL + 1
    assert (
        write(setup, second, "w2", second / "src/proofs/n.py", at=late, unit="b") == ""
    )
    held = claims.held_by(setup.repo, setup.run, "w2")
    assert held is not None
    assert held.unit == "b"
    text = reason(write(setup, first, "w1", first / "src/proofs/n.py", at=late + 1))
    assert "no longer holds unit b" in text
    assert "session w2 took it over" in text
    # A session with no claim may not write in a worktree someone holds.
    other = reason(
        write(setup, setup.repo, "w3", second / "src/proofs/n.py", at=late + 2)
    )
    assert "worktree of unit b" in other
    assert "w2" in other


def test_claim_renewed_while_paused_or_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    assert (
        write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 1, unit="b") == ""
    )
    with locked_run(setup.run) as run:
        assert run is not None
        run.status = "paused"
    assert reason(write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 100))
    held = claims.held_by(setup.repo, setup.run, "w1")
    assert held is not None
    assert held.renewed == NOW + 100
    with locked_run(setup.run) as run:
        assert run is not None
        run.status = "running"
    assert units.set_status(setup.repo, setup.run, "c", "done")  # no record: held
    assert reason(write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 900))
    held = claims.held_by(setup.repo, setup.run, "w1")
    assert held is not None
    assert held.renewed == NOW + 900


def _leave_out_of_scope(setup: Setup, tree: Path) -> Path:
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    _ = (tree / "src/core/a.py").write_text("changed\n")
    command = "echo changed > src/core/a.py"
    assert shell(setup, "PostToolUse", tree, "w1", command, at=NOW + 2) == ""
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 3))
    return inside


def test_git_failure_does_not_lift_the_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = _leave_out_of_scope(setup, tree)
    real = claims.changed_paths
    monkeypatch.setattr(claims, "changed_paths", lambda _tree, _base: None)
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 4))
    assert shell(setup, "PostToolUse", tree, "w1", "true", at=NOW + 5) == ""
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 6))
    assert events("scope-git-failed")
    monkeypatch.setattr(claims, "changed_paths", real)
    _ = git(tree, "checkout", "--", "src/core/a.py")
    assert write(setup, tree, "w1", inside, at=NOW + 7) == ""


def test_git_runs_outside_the_session_and_run_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    _ = _leave_out_of_scope(setup, tree)
    locks = [
        paths.run_dir(setup.run) / "run.json.lock",
        paths.session_file("w1").with_name("w1.json.lock"),
    ]
    held: list[str] = []
    calls: list[str] = []
    real = claims.changed_paths

    def probe(worktree_path: str, base: str) -> list[str] | None:
        calls.append(worktree_path)
        for lock in locks:
            fd = os.open(lock, os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(lock.name)
            finally:
                os.close(fd)
        return real(worktree_path, base)

    monkeypatch.setattr(claims, "changed_paths", probe)
    assert reason(write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 4))
    assert shell(setup, "PostToolUse", tree, "w1", "true", at=NOW + 5) == ""
    assert len(calls) == 2
    assert held == []


def test_git_budget_is_shared_and_bounded(tmp_path: Path) -> None:
    assert gitrun.run_git(str(tmp_path), "--version") is not None
    with gitrun.budget(0.0):
        assert gitrun.run_git(str(tmp_path), "--version") is None
    assert gitrun.run_git(str(tmp_path), "--version") is not None


# ------------------------------------------------------- fix round 2 (review)


def test_stale_prefetch_keeps_a_newer_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Call A prefetches a clean tree; before A takes the session lock,
    another call of the same session leaves a path out of scope. A's stale
    answer must not wipe that deny."""
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    real = scope_gate.prefetch
    nested: list[str] = []

    def stale(
        call: hook.HookInput, session_id: str, environ: Mapping[str, str], now: float
    ) -> object:
        fetched = real(call, session_id, environ, now)
        if not nested and call.name == "PostToolUse":
            nested.append(session_id)
            _ = (tree / "src/core/a.py").write_text("changed\n")
            command = "echo changed > src/core/a.py"
            assert shell(setup, "PostToolUse", tree, "w1", command, at=NOW + 3) == ""
        return fetched

    monkeypatch.setattr(scope_gate, "prefetch", stale)
    assert shell(setup, "PostToolUse", tree, "w1", "true", at=NOW + 2) == ""
    assert nested == ["w1"]
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 4))


def test_claim_refused_in_main_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert take(setup, "a", "s1", NOW, tree=str(setup.repo)) == "main-checkout"
    text = reason(
        write(
            setup, setup.repo, "w1", setup.repo / "src/core/a.py", at=NOW + 1, unit="a"
        )
    )
    assert "main checkout" in text
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w2")
    assert cli.main(["claim", "a"], now=NOW + 2, cwd=str(setup.repo)) == 1
    assert "main checkout" in capsys.readouterr().err
    assert claims.live_units(setup.repo, setup.run, NOW + 3) == frozenset()


def test_integrator_may_write_in_a_held_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    target = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", target, at=NOW + 1, unit="b") == ""
    assert "worktree of unit b" in reason(
        write(setup, setup.repo, "integ", target, at=NOW + 2)
    )
    with locked_run(setup.run) as run:
        assert run is not None
        run.integrator_session = "integ"
    assert write(setup, setup.repo, "integ", target, at=NOW + 3) == ""
    assert "worktree of unit b" in reason(
        write(setup, setup.repo, "w3", target, at=NOW + 4)
    )


# --------------------------------------------------- blocked units come back


def test_holder_told_once_that_its_unit_was_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    assert units.set_status(setup.repo, setup.run, "b", "blocked")
    failed = "check failed with exit 1: pytest"
    ledger.append(
        setup.folder, ledger.BLOCKED, NOW + 2, unit="b", reason="check", text=failed
    )
    text = reason(write(setup, tree, "w1", inside, at=NOW + 3))
    assert "blocked" in text
    assert failed in text
    assert "agent-ops units unblock b" in text
    assert write(setup, tree, "w1", inside, at=NOW + 4) == ""  # told once
    conflict = "the merge failed (conflict in src/proofs/n.py)"
    ledger.append(
        setup.folder,
        ledger.BLOCKED,
        NOW + 5,
        unit="b",
        reason="conflict",
        text=conflict,
    )
    assert conflict in reason(write(setup, tree, "w1", inside, at=NOW + 6))
    assert write(setup, tree, "w1", inside, at=NOW + 7) == ""


def test_unblock_lets_the_unit_be_claimed_again_in_its_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    assert isinstance(take(setup, "b", "s1", NOW, tree=str(tree)), claims.Claim)
    assert units.set_status(setup.repo, setup.run, "b", "blocked")
    later = NOW + TTL + 1
    assert take(setup, "b", "s2", later, tree=str(tree)) == "blocked"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s9")
    assert cli.main(["units", "unblock", "b"], now=later, cwd=str(setup.repo)) == 0
    assert status_of(setup, "b") == "todo"
    unblocked = entries(setup, "unblock")
    assert [e.fields["unit"] for e in unblocked] == ["b"]
    _ = capsys.readouterr()
    assert cli.main(["units", "unblock", "b"], now=later, cwd=str(setup.repo)) == 1
    assert "not blocked" in capsys.readouterr().err
    assert cli.main(["units", "unblock", "zz"], now=later, cwd=str(setup.repo)) == 1
    again = take(setup, "b", "s2", later, tree=str(tree))
    assert isinstance(again, claims.Claim)
    assert again.worktree == str(tree)
