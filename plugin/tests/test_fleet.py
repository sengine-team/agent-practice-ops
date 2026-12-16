"""Tests for drain, the drain report and the one-screen status (plan 2b, task 5)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_ops import claims, cli, collide, fleet, handoffs, hook, ledger, paths, units
from agent_ops.commands import make_runner
from agent_ops.declare import parse_short
from agent_ops.integration import ensure_integration
from agent_ops.runs import create_run, load_run

if TYPE_CHECKING:
    from collections.abc import Mapping

NOW = 1_800_000_000.0
GRACE = 600.0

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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, approve: bool = True
) -> Setup:
    repo = tmp_path / "repo"
    files = {
        "docs/plans/x.md": PLAN,
        ".gitignore": ".worktrees/\n",
        "agent-practice-sprawl.toml": GROWTH,
        "src/core/a.py": "core\n",
        "src/proofs/p.py": "proofs\n",
    }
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
    if approve:
        assert units.record_approval(repo, run.id, units.approve_phrase(found), NOW)
    return Setup(repo.resolve(), run.id)


def worktree(setup: Setup, name: str) -> Path:
    path = setup.repo / ".worktrees" / f"run-{setup.run}-{name}"
    _ = git(
        setup.repo, "worktree", "add", "-q", "-b", f"run/{setup.run}/{name}", str(path)
    )
    return path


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
    data: dict[str, object] = {
        "session_id": session,
        "cwd": str(cwd),
        "hook_event_name": event,
        "prompt_id": "p1",
    }
    if tool:
        data["tool_name"] = tool
        data["tool_input"] = dict(tool_input or {})
    return hook.handle(
        "claude", event, data, environ=environ, now=at, runner=lambda _command: None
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


def shell(setup: Setup, cwd: Path, session: str, command: str, *, at: float) -> str:
    return send(
        setup,
        "PreToolUse",
        cwd,
        session,
        at=at,
        tool="Bash",
        tool_input={"command": command},
    )


def reason(reply: str) -> str:
    assert reply, "expected a deny"
    data = cast("dict[str, dict[str, str]]", json.loads(reply))
    assert data["hookSpecificOutput"]["permissionDecision"] == "deny"
    return data["hookSpecificOutput"]["permissionDecisionReason"]


def claim_a(setup: Setup, session: str = "w1") -> Path:
    """Session ``session`` claims unit a through its first hook call."""
    tree = worktree(setup, "a")
    assert (
        write(setup, tree, session, tree / "src/core/new.py", at=NOW + 1, unit="a")
        == ""
    )
    assert claims.held_by(setup.repo, setup.run, session) is not None
    return tree


# --------------------------------------------------------------------- drain


def test_drain_denies_new_work_and_asks_for_wip_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = claim_a(setup)
    result = fleet.drain(setup.run, now=NOW + 10)
    assert result.grace_s == GRACE
    run = load_run(setup.run)
    assert run is not None
    assert (run.status, run.draining_since) == ("draining", NOW + 10)
    exact = (
        "Commit your work as WIP on your branch, run `agent-ops release`, then stop."
        " Run each as its own command."
    )
    assert (
        reason(write(setup, tree, "w1", tree / "src/core/b.py", at=NOW + 11)) == exact
    )
    assert reason(shell(setup, tree, "w1", "touch src/core/c.py", at=NOW + 12)) == exact
    # What the worker needs to comply stays open.
    read = send(
        setup, "PreToolUse", tree, "w1", at=NOW + 13, tool="Read",
        tool_input={"file_path": str(tree / "src/core/a.py")},
    )  # fmt: skip
    assert read == ""
    assert shell(setup, tree, "w1", "git status --short", at=NOW + 14) == ""
    assert shell(setup, tree, "w1", "git add -A", at=NOW + 15) == ""
    denied = shell(setup, tree, "w1", "git add pyproject.toml", at=NOW + 15)
    assert "protected configuration pyproject.toml" in reason(denied)
    assert shell(setup, tree, "w1", 'git commit -m "WIP"', at=NOW + 16) == ""
    assert shell(setup, tree, "w1", "agent-ops release", at=NOW + 17) == ""
    assert send(setup, "Stop", tree, "w1", at=NOW + 18) == ""
    # A commit outside its own worktree is not part of the wind-down.
    assert (
        reason(shell(setup, setup.repo, "w1", 'git commit -m "x"', at=NOW + 19))
        == exact
    )


LIVE_CHAIN = (
    "git status --short; git diff --quiet && git diff --cached --quiet "
    '|| git commit -qam "WIP: report" ; '
    "/mnt/work/projects/agent-plugins/.worktrees/agent-ops/marketplace/plugins/"
    "agent-ops/scripts/agent-ops release"
)


def test_drain_allows_the_chained_wip_commit_and_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = claim_a(setup)
    _ = fleet.drain(setup.run, now=NOW + 10)
    assert shell(setup, tree, "w1", LIVE_CHAIN, at=NOW + 11) == ""
    assert (
        shell(
            setup, tree, "w1", "git status && git log --oneline\ngit diff", at=NOW + 12
        )
        == ""
    )
    assert shell(setup, tree, "w1", "git add -A; agent-ops release", at=NOW + 13) == ""


@pytest.mark.parametrize(
    "command",
    [
        "git status; rm x",
        "git status && echo hi > f",
        "git commit -am x; curl http://example.com",
        "git status; git log | cat",
        "git status; git -C /tmp status",
        "git status; git -c core.pager=x log",
        "git status && (git log)",
        "git status; echo $(id)",
        "git status; echo `id`",
        "git status; agent-ops release --force",
        "git status; agent-ops claim a",
        "git status &",
        "git status;\nrm x",
        "git status;",
    ],
)
def test_drain_denies_a_chain_with_a_disallowed_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = claim_a(setup)
    _ = fleet.drain(setup.run, now=NOW + 10)
    assert reason(shell(setup, tree, "w1", command, at=NOW + 11)).startswith("Commit")


def test_drain_denies_a_chained_commit_outside_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = claim_a(setup)
    _ = fleet.drain(setup.run, now=NOW + 10)
    chain = "git status; git commit -am x; agent-ops release"
    assert reason(shell(setup, setup.repo, "w1", chain, at=NOW + 11)).startswith(
        "Commit"
    )


def test_drain_lets_a_held_plan_commit_wip_and_stops_the_released_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = claim_a(setup)
    _ = fleet.drain(setup.run, now=NOW + 10)
    plan = setup.repo / "docs/plans/x.md"
    _ = plan.write_text(f"{PLAN}\nChanged by someone.\n")  # clears the approval
    assert shell(setup, tree, "w1", 'git commit -m "WIP"', at=NOW + 11) == ""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w1")
    _ = capsys.readouterr()
    assert cli.main(["release"], now=NOW + 12, cwd=str(tree)) == 0
    text = reason(write(setup, tree, "w1", tree / "src/core/b.py", at=NOW + 13))
    assert "draining" in text
    assert "no longer holds unit a" in text
    assert text.endswith("then stop.")
    run = load_run(setup.run)
    assert run is not None
    report = Path(run.report)
    assert write(setup, tree, "w1", report, at=NOW + 14) == ""


def test_drain_refuses_new_claims_and_spawns_but_not_the_integrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = fleet.drain(setup.run, now=NOW + 10)
    other = worktree(setup, "b")
    # A new session with a unit in its environment does not claim it.
    assert (
        write(setup, other, "w2", other / "src/proofs/z.py", at=NOW + 11, unit="b")
        == ""
    )
    assert claims.held_by(setup.repo, setup.run, "w2") is None
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w2")
    _ = capsys.readouterr()
    assert cli.main(["claim", "b"], now=NOW + 12, cwd=str(other)) == 1
    assert cli.main(["spawn", "b"], now=NOW + 12) == 1
    assert "draining" in capsys.readouterr().err
    # Sessions with no claim work as before, so integrate may still run.
    assert shell(setup, setup.repo, "w3", "agent-ops integrate", at=NOW + 13) == ""


def test_drain_needs_a_running_run_and_keeps_its_first_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first = fleet.drain(setup.run, 30.0, now=NOW + 10)
    again = fleet.drain(setup.run, 99.0, now=NOW + 50)
    assert (again.since, again.grace_s, again.already) == (NOW + 10, 30.0, True)
    assert first.ends == NOW + 40
    other = parse_short("8h other", NOW)
    other.status = "paused"
    other.units_repo = str(setup.repo)
    create_run(other)
    with pytest.raises(fleet.FleetError, match="paused"):
        _ = fleet.drain(other.id, now=NOW)


def test_old_run_records_load_without_the_drain_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    path = paths.run_dir(setup.run) / "run.json"
    data = cast("dict[str, object]", json.loads(path.read_text()))
    _ = data.pop("draining_since")
    _ = data.pop("drain_grace_s")
    _ = path.write_text(json.dumps(data))
    run = load_run(setup.run)
    assert run is not None
    assert (run.draining_since, run.drain_grace_s) == (None, GRACE)


# ------------------------------------------------------------- drain report


def test_drain_report_queues_one_notice_per_claim_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert "not draining" in fleet.drain_report(setup.run, now=NOW)[0]
    for unit in ("a", "b"):
        held = claims.claim(
            setup.repo,
            setup.run,
            unit,
            f"sess-{unit}",
            f"/wt/{unit}",
            f"run/{setup.run}/{unit}",
            NOW + 5,
            base="0" * 40,
        )
        assert not isinstance(held, str)
    ledger.append(setup.folder, "spawn", NOW, unit="a", pane="w1:p2", agent="x")
    _ = fleet.drain(setup.run, GRACE, now=NOW + 10)
    assert "grace period" in fleet.drain_report(setup.run, now=NOW + 100)[0]
    from agent_ops import message_receipts

    assert not message_receipts.list_receipts()
    for wake in (True, False):
        lines = fleet.drain_report(setup.run, now=NOW + 10 + GRACE + 1, wake=wake)
        assert "2 session(s) still hold claims" in lines[0]
        assert any("herdr pane close w1:p2" in line for line in lines)
        assert any("No Herdr pane recorded" in line for line in lines)
    assert not handoffs.list_handoffs(inbox=True)
    (rec,) = message_receipts.list_receipts()
    assert (rec.target, rec.delivery_mode) == ("w1:p2", "idle-only")
    assert fleet.DRAIN_TEXT in rec.body


# -------------------------------------------------------------------- status


def test_status_one_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    folder = setup.folder
    # a is merged, b is claimed, c is blocked, d is done, e and f are todo.
    for unit in ("a", "d"):
        approval = units.load_approval(setup.run)
        assert approval is not None
        row = next(u for u in approval.units.units if u.id == unit)
        units.record_done(setup.run, unit, row.check, NOW)
        assert units.set_status(setup.repo, setup.run, unit, "done")
    tip = ensure_integration(setup.repo, setup.run, make_runner("git")).tip
    ledger.append(folder, "merged", NOW + 1, unit="a", commit=tip, previous="0")
    # A merged entry whose commit is not on the integration branch is no merge.
    ledger.append(folder, "merged", NOW + 1, unit="d", commit="f" * 40)
    assert units.set_status(setup.repo, setup.run, "c", "blocked")
    ledger.append(
        folder,
        "blocked",
        NOW + 2,
        unit="c",
        reason="check",
        text="check failed: pytest",
    )
    got = claims.claim(
        setup.repo, setup.run, "b", "sess-bbbbbbbb", "/wt/b", f"run/{setup.run}/b",
        NOW + 60, base="0" * 40,
    )  # fmt: skip
    assert not isinstance(got, str)
    ledger.append(
        folder, collide.COLLISION, NOW + 3, branch=f"run/{setup.run}/b",
        other=f"run/{setup.run}/e", paths=["src/x.py"],
    )  # fmt: skip
    _ = fleet.drain(setup.run, now=NOW + 70)
    text = fleet.status(setup.run, now=NOW + 120)
    lines = text.splitlines()
    assert len(lines) <= 40
    by_unit = {line.split()[0]: line for line in lines if line.startswith("  ")}
    assert "merged" in by_unit["a"]
    assert tip[:7] in by_unit["a"]
    assert "claimed" in by_unit["b"]
    assert "sess-bbb" in by_unit["b"]
    assert "renewed 1m ago" in by_unit["b"]
    assert "blocked" in by_unit["c"]
    assert "check failed: pytest" in by_unit["c"]
    assert "done" in by_unit["d"]
    assert "todo" in by_unit["e"]
    assert "todo" in by_unit["f"]
    assert "Collisions:" in text
    assert f"run/{setup.run}/b vs run/{setup.run}/e: src/x.py" in text
    assert "Merged: 1 of 6." in text
    assert "Agents: 0 of" in text
    assert "Last progress: none yet." in text
    assert "Draining since" in text
    assert "Plan: approved" in text
    # `agent-ops status` shows the same view for a run with units.
    _ = capsys.readouterr()
    assert cli.main(["status", setup.run], now=NOW + 120) == 0
    assert "Collisions:" in capsys.readouterr().out


def test_status_names_the_approval_phrase_before_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, approve=False)
    found = units.load_units(setup.repo, setup.run)
    assert found is not None
    assert units.approve_phrase(found) in fleet.status(setup.run, now=NOW)


def test_status_of_a_run_without_units_is_the_plan_2_view(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = parse_short("8h plain", NOW)
    create_run(run)
    _ = capsys.readouterr()
    assert cli.main(["status", run.id], now=NOW) == 0
    shown = capsys.readouterr().out.splitlines()
    assert shown == fleet.run_lines(run, now=NOW)
    assert len(shown) == 5
    assert "Blockers: none." in shown


def test_status_shows_skeleton_wait_for_blocked_and_unmerged_skeleton(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, approve=False)
    plan = (
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|----|-------|---------|------------|----------|-------|\n"
        "| w1 | First | core | - | yes | `true` |\n"
        "| w2 | Second | proofs | - | yes | `true` |\n"
        "| w3 | Layout | reports | w1 | no | `true` |\n"
        "| w4 | Follow | dee | w3 | no | `true` |\n"
    )
    _ = (setup.repo / "docs/plans/x.md").write_text(plan)
    assert (
        cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(setup.repo))
        == 0
    )
    loaded = units.load_units(setup.repo, setup.run)
    assert loaded is not None
    assert units.record_approval(
        setup.repo, setup.run, units.approve_phrase(loaded), NOW
    )
    tip = ensure_integration(setup.repo, setup.run, make_runner("git")).tip
    ledger.append(setup.folder, ledger.MERGED, NOW + 1, unit="w1", commit=tip)

    def by_unit() -> dict[str, str]:
        return {
            line.split()[0]: line
            for line in fleet.status(setup.run, now=NOW + 5).splitlines()
            if line.startswith("  ")
        }

    unmerged = by_unit()
    assert "(skeleton)" in unmerged["w2"]
    assert "waits for skeleton w2" in unmerged["w3"]
    assert "waits for w3; skeleton: w2" in unmerged["w4"]

    assert units.set_status(setup.repo, setup.run, "w2", "blocked")
    ledger.append(setup.folder, "blocked", NOW + 2, unit="w2", reason="mis-scoped")
    blocked = by_unit()
    assert "skeleton; mis-scoped" in blocked["w2"]
    assert "waits for blocked skeleton w2" in blocked["w3"]
    assert "waits for w3; blocked skeleton: w2" in blocked["w4"]

    ledger.append(setup.folder, ledger.MERGED, NOW + 3, unit="w2", commit=tip)
    cleared = by_unit()
    assert "skeleton" not in cleared["w3"]
    assert cleared["w4"].endswith("(waits for w3)")
