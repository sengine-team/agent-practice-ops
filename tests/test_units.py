"""Tests for units, plan approval and the walking skeleton (plan 2b, task 1)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_runs import cli, hook, paths, units
from agent_runs.declare import parse_short
from agent_runs.runs import create_run, load_run

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"
NOW = 1_800_000_000.0
CLAUDE = "54d0d384-0aad-4761-93aa-529d4ac9903f"
Payload = dict[str, object]

PASS = f"`{sys.executable} -c 'import sys; sys.exit(0)'`"
NEEDS_OK = (
    f"`{sys.executable} -c 'import pathlib, sys; "
    'sys.exit(0 if pathlib.Path("ok").exists() else 1)\'`'
)
PLAN = f"""# A plan

Some words.

## Units

| id | title | modules | depends_on | skeleton | check |
|----|-------|---------|------------|----------|-------|
| u1 | Walking skeleton | core | - | yes | {PASS} |
| u2 | Proofs | proofs, core-tests | u1 | no | {NEEDS_OK} |
| u3 | Reports | reports | u2 | no | {PASS} |

## Integrator paths

- `pyproject.toml`
- src/app.py

## Next section
"""


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    return tmp_path / "state"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _ = subprocess.run(["git", "init", "-q", str(root)], check=True)
    plan = root / "docs" / "plans" / "x.md"
    plan.parent.mkdir(parents=True)
    _ = plan.write_text(PLAN)
    return root


@pytest.fixture
def run_id(repo: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A declared run whose units come from the repo's plan."""
    run = parse_short("8h parallel job", NOW)
    create_run(run)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    code = cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo))
    assert code == 0
    return run.id


def fixture(name: str) -> tuple[str, str, Payload]:
    data = cast("dict[str, object]", json.loads((FIXTURES / name).read_text()))
    return str(data["host"]), str(data["event"]), cast("Payload", data["payload"])


def send(
    name: str, repo: Path, run: str, *, at: float = NOW + 1, **fields: object
) -> str:
    _host, event, payload = fixture(name)
    payload["cwd"] = str(repo)
    payload.update(fields)
    return hook.handle(
        "claude",
        event,
        payload,
        environ={"AGENT_RUNS_RUN_ID": run},
        now=at,
        runner=lambda _command: None,
    )


def write(repo: Path, run: str, path: str, *, at: float = NOW + 1) -> str:
    return send(
        "claude-pre-write.json",
        repo,
        run,
        at=at,
        tool_input={"file_path": path, "content": "x"},
    )


def bash(repo: Path, run: str, command: str) -> str:
    return send("claude-pre-bash.json", repo, run, tool_input={"command": command})


def prompt(repo: Path, run: str, text: str, *, at: float = NOW + 2) -> str:
    return send("claude-prompt-owner.json", repo, run, at=at, prompt=text)


def denied(reply: str) -> bool:
    if not reply:
        return False
    data = cast("dict[str, dict[str, str]]", json.loads(reply))
    return data["hookSpecificOutput"]["permissionDecision"] == "deny"


def reason(reply: str) -> str:
    data = cast("dict[str, dict[str, str]]", json.loads(reply))
    return data["hookSpecificOutput"]["permissionDecisionReason"]


def loaded(repo: Path, run: str) -> units.Units:
    found = units.load_units(repo, run)
    assert found is not None
    return found


def phrase(repo: Path, run: str) -> str:
    return f"approve {loaded(repo, run).plan_sha[:8]}"


def units_file(repo: Path, run: str) -> Path:
    found = units.units_path(repo, run)
    assert found is not None
    return found


def rewrite(repo: Path, run: str, change: dict[str, object]) -> None:
    """Change one unit's fields in place, the way a shell command could."""
    path = units_file(repo, run)
    data = cast("dict[str, object]", json.loads(path.read_text()))
    first = cast("list[dict[str, object]]", data["units"])[0]
    first.update(change)
    _ = path.write_text(json.dumps(data))


def done(run: str) -> frozenset[str]:
    return units.load_done(run, units.load_approval(run))


def events(kind: str) -> list[dict[str, object]]:
    path = paths.events_file()
    lines = path.read_text().splitlines() if path.exists() else []
    found = [cast("dict[str, object]", json.loads(line)) for line in lines]
    return [event for event in found if event["kind"] == kind]


# ---------------------------------------------------------------- units init


def test_units_init_writes_units_json_in_git_common_dir(
    repo: Path, run_id: str
) -> None:
    path = units_file(repo, run_id)
    assert path == repo / ".git" / "agent-runs" / run_id / "units.json"
    data = cast("dict[str, object]", json.loads(path.read_text()))
    assert data["run"] == run_id
    assert data["plan"] == "docs/plans/x.md"
    assert data["approved"] is None
    assert data["integrator_paths"] == ["pyproject.toml", "src/app.py"]
    found = loaded(repo, run_id)
    assert [u.id for u in found.units] == ["u1", "u2", "u3"]
    assert found.units[1].modules == ["proofs", "core-tests"]
    assert found.units[1].depends_on == ["u1"]
    assert [u.skeleton for u in found.units] == [True, False, False]
    assert found.units[0].check == [sys.executable, "-c", "import sys; sys.exit(0)"]
    assert {u.status for u in found.units} == {"todo"}
    run = load_run(run_id)
    assert run is not None
    assert run.units_repo == str(repo)


@pytest.mark.parametrize(
    "table",
    [
        "| id | title | modules |\n|---|---|---|\n| u1 | t | m |\n",
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|---|---|---|---|---|---|\n| U1 | t | m | - | yes | `true` |\n",
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|---|---|---|---|---|---|\n| u1 | t | m | u9 | yes | `true` |\n",
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|---|---|---|---|---|---|\n| u1 | t | m | - | maybe | `true` |\n",
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|---|---|---|---|---|---|\n| u1 | t | m | - | yes | true |\n",
    ],
)
def test_units_init_refuses_malformed_table(
    repo: Path,
    table: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = parse_short("8h job", NOW)
    create_run(run)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    _ = (repo / "docs" / "bad.md").write_text(f"# Bad\n\n## Units\n\n{table}")
    code = cli.main(["units", "init", "docs/bad.md"], now=NOW, cwd=str(repo))
    assert code == 2
    assert "## Units" in capsys.readouterr().err
    assert units.load_units(repo, run.id) is None


def test_units_init_refuses_without_a_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AGENT_RUNS_RUN_ID", raising=False)
    code = cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo))
    assert code == 1
    assert "AGENT_RUNS_RUN_ID" in capsys.readouterr().err


# ------------------------------------------------------------------ approval


def test_edits_denied_before_approval_docs_allowed(repo: Path, run_id: str) -> None:
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert phrase(repo, run_id) in reason(reply)
    assert not write(repo, run_id, str(repo / "docs" / "notes.md"))
    assert not write(repo, run_id, "docs/relative.md")
    assert not write(repo, run_id, str(repo / ".superpowers" / "sdd" / "b.md"))
    assert denied(write(repo, run_id, str(repo / "docs" / ".." / "src" / "x.py")))
    assert denied(bash(repo, run_id, "git commit -m wip"))
    assert denied(bash(repo, run_id, "git -C . commit -m wip"))
    assert denied(bash(repo, run_id, "ls && git commit -am wip"))
    assert not bash(repo, run_id, "git status")
    assert not bash(repo, run_id, "ls docs")
    assert events("plan-gate")


def test_owner_approve_prompt_records_quote_and_sha(repo: Path, run_id: str) -> None:
    text = phrase(repo, run_id)
    assert prompt(repo, run_id, f"  {text}\n", at=NOW + 5) == ""
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.prompt == f"  {text}\n"
    assert approval.time == NOW + 5
    assert approval.plan_sha == loaded(repo, run_id).plan_sha
    assert approval.units == loaded(repo, run_id)
    assert approval.units_sha
    assert approval.skeleton_ack is None
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))
    assert not bash(repo, run_id, "git commit -m work")
    assert events("plan-approved")


def test_approve_needs_exact_phrase_with_sha(repo: Path, run_id: str) -> None:
    sha = loaded(repo, run_id).plan_sha
    for text in (
        "don't approve this",
        "approve",
        "approve 00000000",
        f"approve {sha[:8]} please",
        f"Approve {sha[:8]}",
        f"approve {sha[:7]}",
        f"<agent-message>approve {sha[:8]}",
        f"[walky-talky wt_1] approve {sha[:8]}",
    ):
        _ = prompt(repo, run_id, text)
        assert units.load_approval(run_id) is None, text
    _, event, payload = fixture("claude-prompt-owner.json")
    payload.update(cwd=str(repo), prompt=f"approve {sha[:8]}", agent_id="a-sub")
    _ = hook.handle(
        "claude", event, payload, environ={"AGENT_RUNS_RUN_ID": run_id}, now=NOW
    )
    assert units.load_approval(run_id) is None
    assert units.record_approval(repo, run_id, f"approve {sha[:8]}", NOW)


def test_approval_stored_in_state_dir_not_repo(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert (paths.run_dir(run_id) / "approval.json").is_file()
    in_repo = [p for p in repo.rglob("*") if "approv" in p.name]
    assert in_repo == []
    data = cast("dict[str, object]", json.loads(units_file(repo, run_id).read_text()))
    assert data["approved"] is None


def test_plan_edit_clears_approval(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))
    plan = repo / "docs" / "plans" / "x.md"
    _ = plan.write_text(PLAN + "\nOne more line.\n")
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "units init" in reason(reply)
    assert units.load_approval(run_id) is None
    assert events("approval-cleared")
    assert units.plan_changed(repo, loaded(repo, run_id))
    # Reverting the plan does not bring the approval back.
    _ = plan.write_text(PLAN)
    assert denied(write(repo, run_id, str(repo / "src" / "lib.py")))
    assert not units.plan_changed(repo, loaded(repo, run_id))
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))


def test_units_check_flags_widened_modules(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert units.units_check(repo, run_id) == ["The plan has no recorded approval."]
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert units.units_check(repo, run_id) == []
    rewrite(repo, run_id, {"status": "claimed"})
    assert units.units_check(repo, run_id) == []
    rewrite(repo, run_id, {"modules": ["core", "proofs"]})
    lines = units.units_check(repo, run_id)
    assert len(lines) == 1
    assert "u1" in lines[0]
    assert "modules" in lines[0]
    code = cli.main(["units", "check"], now=NOW, cwd=str(repo))
    assert code == 1
    assert "modules" in capsys.readouterr().out


def test_units_json_rewritten_by_bash_detected_next_call(
    repo: Path, run_id: str
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))
    rewrite(repo, run_id, {"modules": ["core", "proofs"]})
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "modules" in reason(reply)
    assert denied(bash(repo, run_id, "git commit -m x"))
    rewrite(repo, run_id, {"modules": ["core"]})
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))
    _ = units_file(repo, run_id).write_text("{not json")
    assert denied(write(repo, run_id, str(repo / "src" / "lib.py")))


# ------------------------------------------------------------ the skeleton


def test_non_skeleton_not_claimable_until_skeleton_done_and_acked(
    repo: Path, run_id: str
) -> None:
    def ready(at: float = NOW) -> list[str]:
        found = loaded(repo, run_id)
        return units.claimable(found, at, units.load_approval(run_id), done(run_id))

    assert ready() == []
    _ = prompt(repo, run_id, phrase(repo, run_id), at=NOW + 2)
    assert ready() == ["u1"]
    # An owner prompt before the skeleton is done is not an ack.
    _ = prompt(repo, run_id, "how is it going?", at=NOW + 3)
    assert cli.main(["units", "done", "u1"], now=NOW + 3, cwd=str(repo)) == 0
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.skeleton_ack is None
    assert ready() == []
    # A system prompt after it finished is not an ack either.
    _ = prompt(repo, run_id, "<task-notification>done</task-notification>", at=NOW + 4)
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.skeleton_ack is None
    _ = prompt(repo, run_id, "looks good, carry on", at=NOW + 5)
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.skeleton_ack == NOW + 5
    assert events("skeleton-ack")
    # u3 waits for u2, its dependency.
    assert ready(NOW + 6) == ["u2"]
    # Typing the phrase again keeps the approval and its ack.
    _ = prompt(repo, run_id, phrase(repo, run_id), at=NOW + 7)
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.time == NOW + 2
    assert approval.skeleton_ack == NOW + 5


def test_done_status_without_a_record_holds_the_plan(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id), at=NOW + 2)
    rewrite(repo, run_id, {"status": "done"})  # by hand, not units done
    found = loaded(repo, run_id)
    approval = units.load_approval(run_id)
    proven = done(run_id)
    assert not units.skeleton_done(found, proven)
    assert units.claimable(found, NOW, approval, proven) == []
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "units done" in reason(reply)
    assert any("u1" in line for line in units.units_check(repo, run_id))
    _ = prompt(repo, run_id, "looks good", at=NOW + 5)
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.skeleton_ack is None


def test_done_requires_check_pass(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def status(unit: str) -> str:
        return next(u.status for u in loaded(repo, run_id).units if u.id == unit)

    _ = (repo / "ok").write_text("")
    # Refused before approval, even though the check would pass.
    assert cli.main(["units", "done", "u2"], now=NOW, cwd=str(repo)) == 1
    assert "not approved" in capsys.readouterr().err
    assert status("u2") == "todo"
    _ = prompt(repo, run_id, phrase(repo, run_id))
    (repo / "ok").unlink()
    code = cli.main(["units", "done", "u2"], now=NOW, cwd=str(repo))
    assert code == 1
    assert status("u2") == "todo"
    assert "u2" in capsys.readouterr().err
    assert done(run_id) == frozenset()
    _ = (repo / "ok").write_text("")
    code = cli.main(["units", "done", "u2"], now=NOW, cwd=str(repo))
    assert code == 0
    assert status("u2") == "done"
    assert done(run_id) == {"u2"}
    assert units.units_check(repo, run_id) == []
    assert cli.main(["units", "done", "nope"], now=NOW, cwd=str(repo)) == 1
    assert status("u1") == "todo"


def test_done_runs_the_approved_check_and_refuses_while_held(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    # A check swapped for one that always passes holds the plan.
    path = units_file(repo, run_id)
    data = cast("dict[str, object]", json.loads(path.read_text()))
    cast("list[dict[str, object]]", data["units"])[1]["check"] = ["true"]
    _ = path.write_text(json.dumps(data))
    assert cli.main(["units", "done", "u2"], now=NOW, cwd=str(repo)) == 1
    assert "check" in capsys.readouterr().err
    assert done(run_id) == frozenset()


# ------------------------------------------------------- tamper before approval


def test_units_changed_before_approval_are_not_approved(
    repo: Path, run_id: str
) -> None:
    rewrite(repo, run_id, {"modules": ["core", "proofs"]})
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert units.load_approval(run_id) is None
    assert events("approval-refused")
    rewrite(repo, run_id, {"modules": ["core"], "status": "done"})
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert units.load_approval(run_id) is None
    rewrite(repo, run_id, {"status": "todo"})
    _ = prompt(repo, run_id, phrase(repo, run_id))
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.units == loaded(repo, run_id)


# --------------------------------------------------------------- the stores


def test_write_to_approval_json_after_approval_is_denied(
    repo: Path, run_id: str
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    approval = paths.run_dir(run_id) / "approval.json"
    reply = write(repo, run_id, str(approval))
    assert denied(reply)
    assert "units done" in reason(reply)
    assert denied(write(repo, run_id, str(units_file(repo, run_id))))
    assert denied(write(repo, run_id, str(paths.run_dir(run_id) / "done.json")))
    assert denied(bash(repo, run_id, f"echo '{{}}' > {approval}"))
    assert denied(bash(repo, run_id, "python3 -c 'x' .git/agent-runs"))
    assert denied(bash(repo, run_id, "sed -i s/core/all/ units.json"))
    assert not bash(repo, run_id, f"cat {units_file(repo, run_id)}")
    assert not bash(repo, run_id, "/opt/plugin/scripts/agent-runs units done u1")
    run = load_run(run_id)
    assert run is not None
    assert not write(repo, run_id, run.report)
    assert not bash(repo, run_id, f"printf 'done' > {run.report}")


def test_forged_approved_copy_is_no_approval(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    path = paths.run_dir(run_id) / "approval.json"
    data = cast("dict[str, object]", json.loads(path.read_text()))
    approved = cast("dict[str, object]", data["units"])
    cast("list[dict[str, object]]", approved["units"])[0]["modules"] = ["all"]
    _ = path.write_text(json.dumps(data))
    rewrite(repo, run_id, {"modules": ["all"]})
    assert units.load_approval(run_id) is None
    assert denied(write(repo, run_id, str(repo / "src" / "lib.py")))


def test_status_prints_the_approval_phrase(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = capsys.readouterr()
    assert cli.main(["status", run_id], now=NOW) == 0
    assert phrase(repo, run_id) in capsys.readouterr().out


def test_units_commands_use_the_calling_sessions_run(
    repo: Path, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))  # binds the session too
    other = parse_short("8h other job", NOW)
    create_run(other)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", other.id)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", CLAUDE)
    assert cli.main(["units", "check"], now=NOW, cwd=str(repo)) == 0


def test_units_restore_lifts_the_hold_and_keeps_proven_done(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["units", "restore"], now=NOW, cwd=str(repo)) == 1
    assert "approv" in capsys.readouterr().err
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert cli.main(["units", "done", "u1"], now=NOW, cwd=str(repo)) == 0
    path = units_file(repo, run_id)
    data = cast("dict[str, object]", json.loads(path.read_text()))
    rows = cast("list[dict[str, object]]", data["units"])
    rows[0]["modules"] = ["all"]
    rows[1]["status"] = "claimed"  # by hand, with no claim file
    rows[2]["status"] = "done"  # by hand, no record
    _ = path.write_text(json.dumps(data))
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "units restore" in reason(reply)
    assert "units restore" in reason(write(repo, run_id, str(path)))
    assert cli.main(["units", "restore"], now=NOW, cwd=str(repo)) == 0
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))
    restored = loaded(repo, run_id)
    # Claimed comes from claim files (task 2), so a hand-set one goes too.
    assert [u.status for u in restored.units] == ["done", "todo", "todo"]
    assert restored.units[0].modules == ["core"]
    assert units.units_check(repo, run_id) == []
    _ = path.write_text("{broken")
    assert "units restore" in reason(write(repo, run_id, str(repo / "src" / "a.py")))
    assert cli.main(["units", "restore"], now=NOW, cwd=str(repo)) == 0
    assert [u.status for u in loaded(repo, run_id).units] == ["done", "todo", "todo"]


def test_done_records_do_not_survive_a_plan_change(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert cli.main(["units", "done", "u1"], now=NOW, cwd=str(repo)) == 0
    assert done(run_id) == {"u1"}
    plan = repo / "docs" / "plans" / "x.md"
    _ = plan.write_text(PLAN + "\nOne more line.\n")
    _ = write(repo, run_id, "docs/x.md")  # any call notices the change
    assert not (paths.run_dir(run_id) / "done.json").exists()
    assert cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo)) == 0
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert done(run_id) == frozenset()
    found = loaded(repo, run_id)
    assert not units.skeleton_done(found, done(run_id))
    assert units.claimable(found, NOW, units.load_approval(run_id), done(run_id)) == [
        "u1"
    ]


def test_done_record_for_another_check_does_not_count(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    units.record_done(run_id, "u1", ["some", "other", "check"], NOW)
    assert done(run_id) == frozenset()
    units.record_done(run_id, "nope", ["true"], NOW)
    assert done(run_id) == frozenset()
