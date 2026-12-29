"""Tests for units, plan approval and the walking skeleton (plan 2b, task 1)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_ops import (
    claims,
    cli,
    dispatch,
    divisions,
    handoffs,
    hook,
    ledger,
    paths,
    runs,
    units,
    units_codec,
    units_store,
)
from agent_ops.commands import make_runner
from agent_ops.declare import parse_short
from agent_ops.integration import ensure_integration, merged_units
from agent_ops.runs import all_runs, create_run, load_run, load_session

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"
NOW = 1_800_000_000.0
CLAUDE = "00000000-0000-4000-8000-000000000001"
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


def _growth(*names: str) -> str:
    blocks = [
        f'[[module]]\nname = "{name}"\npaths = ["src/{name}/**"]\n'
        f'budget_lines = 1000\nreason = "{name}"\n'
        for name in names
    ]
    return '[growth]\ntests = ["tests/**"]\n\n' + "\n".join(blocks)


GROWTH = _growth("core", "proofs", "core-tests", "reports")


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    return tmp_path / "state"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    empty = tmp_path / "gitconfig"
    _ = empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "test@example.invalid")
    root = tmp_path / "repo"
    plan = root / "docs" / "plans" / "x.md"
    plan.parent.mkdir(parents=True)
    _ = plan.write_text(PLAN)
    _ = (root / "agent-practice-sprawl.toml").write_text(GROWTH)
    _ = (root / ".gitignore").write_text(".worktrees/\n")
    _ = git(tmp_path, "init", "-q", "-b", "main", str(root))
    _ = git(root, "add", "-A")
    _ = git(root, "commit", "-q", "-m", "init")
    return root.resolve()


def hold(
    repo: Path,
    run: str,
    unit: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    session: str = "w1",
    at: float = NOW,
) -> Path:
    """A live claim on ``unit`` by ``session`` in its own folder, which the
    calling shell then works in. The claim file is written as claims writes
    it, so the test does not depend on the claim gates."""
    tree = repo / ".worktrees" / f"run-{run}-{unit}"
    tree.mkdir(parents=True, exist_ok=True)
    folder = units.units_dir(repo, run)
    assert folder is not None
    (folder / "claims").mkdir(parents=True, exist_ok=True)
    record = {
        "unit": unit,
        "holder": session,
        "worktree": str(tree),
        "branch": f"run/{run}/{unit}",
        "base": "0" * 40,
        "renewed": at,
        "ttl_s": 1200,
    }
    _ = (folder / "claims" / f"{unit}.json").write_text(json.dumps(record))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
    return tree


def merge(repo: Path, run: str, unit: str) -> None:
    """What `agent-ops integrate` leaves for a merged unit: a merged ledger
    entry whose commit is on the integration branch."""
    tip = ensure_integration(repo, run, make_runner("git")).tip
    folder = units.units_dir(repo, run)
    assert folder is not None
    ledger.append(folder, ledger.MERGED, NOW, unit=unit, commit=tip)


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


def allow_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep these approval-path tests independent of sprawl's parser."""
    monkeypatch.setattr(
        units.modules,
        "load_modules",
        lambda _repo: units.modules.ModuleMap(
            "sprawl-toml",
            names=frozenset({"core", "proofs", "core-tests", "reports"}),
        ),
    )


def codex_owner_prompt(repo: Path, run: str, prompt_text: str, at: float) -> str:
    _host, event, payload = fixture("codex-prompt-owner.json")
    payload.update(cwd=str(repo), prompt=prompt_text)
    return hook.handle(
        "codex",
        event,
        payload,
        environ={"AGENT_RUNS_RUN_ID": run},
        now=at,
        runner=lambda _command: None,
    )


# ---------------------------------------------------------------- units init


def test_initial_units_init_authorizes_and_binds_codex(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allow_modules(monkeypatch)
    run = parse_short("8h parallel job", NOW)
    create_run(run)
    _host, _event, payload = fixture("codex-prompt-owner.json")
    session_id = str(payload["session_id"])
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    monkeypatch.setenv("CODEX_THREAD_ID", session_id)

    assert cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo)) == 0

    approval = units.load_approval(run.id)
    assert approval is not None
    assert approval.plan_sha == loaded(repo, run.id).plan_sha
    session = load_session(session_id)
    assert session is not None
    assert session.run_id == run.id
    assert units.claimable(loaded(repo, run.id), NOW, approval, frozenset()) == ["u1"]


def test_changed_plan_requires_the_session_that_showed_that_revision(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allow_modules(monkeypatch)
    run = parse_short("8h parallel job", NOW)
    create_run(run)
    _host, _event, payload = fixture("codex-prompt-owner.json")
    first_session = str(payload["session_id"])
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    monkeypatch.setenv("CODEX_THREAD_ID", first_session)
    assert cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo)) == 0

    plan = repo / "docs" / "plans" / "x.md"
    _ = plan.write_text(PLAN + "\nFirst revision.\n")
    assert cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo)) == 0
    first_pending = load_session(first_session)
    assert first_pending is not None
    assert first_pending.pending_plan_sha == loaded(repo, run.id).plan_sha

    second_session = "00000000-0000-7000-8000-00000000002c"
    monkeypatch.setenv("CODEX_THREAD_ID", second_session)
    _ = plan.write_text(PLAN + "\nSecond revision.\n")
    assert (
        cli.main(["units", "init", "docs/plans/x.md"], now=NOW + 1, cwd=str(repo)) == 0
    )

    _ = codex_owner_prompt(repo, run.id, "approve", NOW + 2)
    approval = units.load_approval(run.id)
    assert approval is not None
    assert approval.plan_sha != loaded(repo, run.id).plan_sha

    _host, event, second_payload = fixture("codex-prompt-owner.json")
    second_payload.update(cwd=str(repo), prompt="approve", session_id=second_session)
    _ = hook.handle(
        "codex",
        event,
        second_payload,
        environ={"AGENT_RUNS_RUN_ID": run.id},
        now=NOW + 3,
        runner=lambda _command: None,
    )
    approval = units.load_approval(run.id)
    assert approval is not None
    assert approval.plan_sha == loaded(repo, run.id).plan_sha


def test_units_init_writes_units_json_in_git_common_dir(
    repo: Path, run_id: str
) -> None:
    path = units_file(repo, run_id)
    assert path == repo / ".git" / "agent-ops" / run_id / "units.json"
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


def test_config_writes_are_exact_and_frozen_in_approval(repo: Path) -> None:
    plan = repo / "docs" / "plans" / "x.md"
    source = f"""# A plan

## Units

| id | title | modules | depends_on | skeleton | check | config_writes |
| --- | --- | --- | --- | --- | --- | --- |
| u1 | Walking skeleton | core | - | yes | {PASS} | settings/tool.toml |

## Integrator config writes

- `agent-ops-guard.toml`
"""
    _ = plan.write_text(source)
    run_id = "r-20270115-0300-c0de"
    _, initialized = units.init_units(plan, run_id, now=NOW)
    approval = units.load_approval(run_id)
    assert initialized.units[0].config_writes == ["settings/tool.toml"]
    assert initialized.integrator_config_writes == ["agent-ops-guard.toml"]
    assert approval is not None
    assert approval.units == initialized

    _ = plan.write_text(source.replace("settings/tool.toml", "settings/other.toml"))
    _, revised = units.init_units(plan, run_id, now=NOW + 1)
    assert any(
        "config_writes changed" in line
        for line in units.diff_units(approval.units, revised)
    )


def test_config_writes_reject_globs() -> None:
    source = f"""# A plan

## Units

| id | title | modules | depends_on | skeleton | check | config_writes |
| --- | --- | --- | --- | --- | --- | --- |
| u1 | Walking skeleton | core | - | yes | {PASS} | settings/*.toml |
"""
    with pytest.raises(ValueError, match="config_writes"):
        _ = units.parse_plan_full(source)


def test_units_codec_rejects_unsafe_config_writes() -> None:
    from agent_ops.units_codec import units_from

    payload = {
        "run": "r-20261211-0000-0000",
        "plan": "docs/plan.md",
        "plan_sha": "abc",
        "integrator_paths": [],
        "integrator_config_writes": ["../escape.toml"],
        "units": [],
    }
    with pytest.raises(ValueError, match="integrator_config_writes"):
        _ = units_from(payload)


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
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|---|---|---|---|---|---|\n| -u1 | t | core | - | yes | `true` |\n",
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|---|---|---|---|---|---|\n| integration | t | core | - | yes | `true` |\n",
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


def test_units_init_refuses_unknown_module_names(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A module agent-practice-sprawl.toml does not declare would deny every write of its
    unit, so units init refuses it and names it."""
    run = parse_short("8h job", NOW)
    create_run(run)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    table = (
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|---|---|---|---|---|---|\n"
        "| u1 | t | core, prooves | - | yes | `true` |\n"
    )
    _ = (repo / "docs" / "typo.md").write_text(f"# Typo\n\n## Units\n\n{table}")
    code = cli.main(["units", "init", "docs/typo.md"], now=NOW, cwd=str(repo))
    assert code == 2
    err = capsys.readouterr().err
    assert "prooves" in err
    assert "core (unit" not in err  # only the unknown name is listed
    assert units.load_units(repo, run.id) is None


def test_units_init_without_sprawl_toml_allows_only_unassigned(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = parse_short("8h job", NOW)
    create_run(run)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    (repo / "agent-practice-sprawl.toml").unlink()
    code = cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo))
    assert code == 2
    err = capsys.readouterr().err
    assert "agent-practice-sprawl.toml" in err
    assert "unassigned" in err
    table = (
        "| id | title | modules | depends_on | skeleton | check |\n"
        "|---|---|---|---|---|---|\n"
        "| u1 | t | unassigned | - | yes | `true` |\n"
    )
    _ = (repo / "docs" / "one.md").write_text(f"# One\n\n## Units\n\n{table}")
    assert cli.main(["units", "init", "docs/one.md"], now=NOW, cwd=str(repo)) == 0


def test_units_init_refuses_without_a_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AGENT_RUNS_RUN_ID", raising=False)
    code = cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo))
    assert code == 1
    assert "AGENT_RUNS_RUN_ID" in capsys.readouterr().err


# ------------------------------------------------------------------ approval


def test_initial_authorization_allows_edits_and_commits(
    repo: Path, run_id: str
) -> None:
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert not denied(reply)
    assert not write(repo, run_id, str(repo / "docs" / "notes.md"))
    assert not write(repo, run_id, "docs/relative.md")
    assert not write(repo, run_id, str(repo / ".superpowers" / "sdd" / "b.md"))
    assert not write(repo, run_id, str(repo / "docs" / ".." / "src" / "x.py"))
    assert not bash(repo, run_id, "git commit -m wip")
    assert not bash(repo, run_id, "git -C . commit -m wip")
    assert not bash(repo, run_id, "ls && git commit -am wip")
    assert not bash(repo, run_id, "git status")
    assert not bash(repo, run_id, "ls docs")
    assert not events("plan-gate")


def test_initial_authorization_records_the_exact_plan(repo: Path, run_id: str) -> None:
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.prompt == "initial units init"
    assert approval.plan_sha == loaded(repo, run_id).plan_sha
    assert approval.units == loaded(repo, run_id)
    assert approval.units_sha
    assert approval.skeleton_ack is None
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))
    assert not bash(repo, run_id, "git commit -m work")
    assert events("plan-approved")


def test_changed_plan_needs_short_exact_confirmation(repo: Path, run_id: str) -> None:
    plan = repo / "docs" / "plans" / "x.md"
    _ = plan.write_text(PLAN + "\nRevised scope.\n")
    assert cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo)) == 0
    for text in (
        "don't approve this",
        "approve please",
        "Approve",
        "approve 00000000",
    ):
        assert not units.record_approval(repo, run_id, text, NOW), text
    assert units.record_approval(repo, run_id, "approve", NOW)


def test_plan_rule_edit_shows_unchanged_parsed_scope(repo: Path, run_id: str) -> None:
    plan = repo / "docs" / "plans" / "x.md"
    rule = "- Use existing charter-permitted imports."
    _ = plan.write_text(
        PLAN.replace("Some words.", f"Some words.\n\n### Worker rules\n\n{rule}")
    )
    for reinit in (False, True):
        if reinit:
            _ = units.init_units(plan, run_id)
        reply = write(repo, run_id, str(repo / "src" / "lib.py"))
        assert denied(reply)
        assert "Parsed scope unchanged" in reason(reply)
        assert f"+{rule}" in reason(reply)
        assert "prior authorization" in reason(reply)
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.plan_sha != loaded(repo, run_id).plan_sha


def test_line_endings_hold_is_mechanical(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = repo / "docs" / "plans" / "x.md"
    _ = plan.write_bytes(PLAN.replace("\n", "\r\n").encode())
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "Mechanical fingerprint hold" in reason(reply)
    assert "Restore the approved bytes" in reason(reply)
    assert "confirm" not in reason(reply)
    assert cli.main(["units", "init", str(plan)], now=NOW, cwd=str(repo)) == 0
    assert "Mechanical fingerprint hold" in capsys.readouterr().out
    _ = prompt(repo, run_id, "approve")
    assert not units.plan_state(repo, run_id).confirmable
    _ = plan.write_text(PLAN)
    assert cli.main(["units", "restore"], now=NOW, cwd=str(repo)) == 0
    assert units.plan_state(repo, run_id).held == ""


def test_scope_revision_shows_checks_dependencies_and_prose(
    repo: Path, run_id: str
) -> None:
    plan = repo / "docs" / "plans" / "x.md"
    revised = PLAN.replace("Some words.", "Guarantee remote writes.")
    revised = revised.replace(
        f"| reports | u2 | no | {PASS}", "| reports | u1 | no | `false`"
    )
    _ = plan.write_text(revised)
    held = units.plan_state(repo, run_id).held
    assert "Parsed scope changed" in held
    assert "unit u3: depends_on changed from ['u2'] to ['u1']" in held
    assert "unit u3: check changed from" in held
    assert "to ['false']" in held
    assert "-Some words.\n+Guarantee remote writes." in held


def test_legacy_approval_reports_when_approved_source_is_unavailable(
    repo: Path, run_id: str
) -> None:
    record = units.approval_path(run_id)
    approval = cast("dict[str, object]", json.loads(record.read_text()))
    del approval["plan_source"]
    _ = record.write_text(json.dumps(approval))
    assert units.plan_state(repo, run_id).held == ""
    _ = (repo / "docs" / "plans" / "x.md").write_text(PLAN + "\nNew guarantee.\n")
    held = units.plan_state(repo, run_id).held
    assert "Parsed scope unchanged" in held
    assert "Approved plan source unavailable" in held


def test_approval_stored_in_state_dir_not_repo(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    assert (paths.run_dir(run_id) / "approval.json").is_file()
    in_repo = [p for p in repo.rglob("*") if "approv" in p.name]
    assert in_repo == []
    data = cast("dict[str, object]", json.loads(units_file(repo, run_id).read_text()))
    assert data["approved"] is None


def test_plan_edit_holds_edits_and_keeps_approval_and_done(
    repo: Path, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A changed plan holds edits but deletes nothing: not the approval, not
    the done records, and not from a read-only view such as status."""
    _ = prompt(repo, run_id, phrase(repo, run_id))
    tree = hold(repo, run_id, "u1", monkeypatch)
    assert cli.main(["units", "done", "u1"], now=NOW, cwd=str(tree)) == 0
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))
    plan = repo / "docs" / "plans" / "x.md"
    _ = plan.write_text(PLAN + "\nOne more line.\n")
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "units init" in reason(reply)
    assert cli.main(["status", run_id], now=NOW) == 0
    assert units.load_approval(run_id) is not None
    assert (paths.run_dir(run_id) / "done.json").is_file()
    assert done(run_id) == {"u1"}
    assert not events("approval-cleared")
    assert units.plan_changed(repo, loaded(repo, run_id))
    # Put back, it is the approved plan again.
    _ = plan.write_text(PLAN)
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))
    assert done(run_id) == {"u1"}


def test_missing_plan_holds_without_deleting(repo: Path, run_id: str) -> None:
    """A branch without the plan file holds edits until it is back."""
    _ = prompt(repo, run_id, phrase(repo, run_id))
    plan = repo / "docs" / "plans" / "x.md"
    plan.unlink()
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "missing" in reason(reply)
    assert units.load_approval(run_id) is not None
    _ = plan.write_text(PLAN)
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))


def test_units_init_refused_while_approved_and_unchanged(
    repo: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    tree = hold(repo, run_id, "u1", monkeypatch)
    assert cli.main(["units", "done", "u1"], now=NOW, cwd=str(tree)) == 0
    _ = capsys.readouterr()
    code = cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo))
    assert code == 1
    assert "approved" in capsys.readouterr().err
    assert done(run_id) == {"u1"}
    assert [u.status for u in loaded(repo, run_id).units] == ["done", "todo", "todo"]


def test_units_init_never_moves_units_to_another_repo(
    repo: Path, run_id: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "other"
    _ = git(tmp_path, "init", "-q", "-b", "main", str(other))
    (other / "docs").mkdir()
    _ = (other / "docs" / "x.md").write_text(PLAN)
    _ = (other / "agent-practice-sprawl.toml").write_text(GROWTH)
    code = cli.main(["units", "init", "docs/x.md"], now=NOW, cwd=str(other))
    assert code == 1
    assert str(repo) in capsys.readouterr().err
    run = load_run(run_id)
    assert run is not None
    assert run.units_repo == str(repo)
    assert units.load_units(other.resolve(), run_id) is None


def test_units_init_on_a_changed_plan_keeps_progress_whose_check_is_unchanged(
    repo: Path, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    for unit, session in (("u1", "w1"), ("u3", "w3")):
        tree = hold(repo, run_id, unit, monkeypatch, session=session)
        assert cli.main(["units", "done", unit], now=NOW, cwd=str(tree)) == 0
    assert done(run_id) == {"u1", "u3"}
    plan = repo / "docs" / "plans" / "x.md"
    other_check = f"`{sys.executable} -c pass`"
    changed = PLAN.replace(
        f"| reports | u2 | no | {PASS} |", f"| reports | u2 | no | {other_check} |"
    )
    assert changed != PLAN
    _ = plan.write_text(changed)
    assert cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo)) == 0
    # u1 kept its status and record; u3's check changed, so it starts again.
    assert [u.status for u in loaded(repo, run_id).units] == ["done", "todo", "todo"]
    record = (paths.run_dir(run_id) / "done.json").read_text()
    assert sorted(json.loads(record)) == ["u1"]
    # Held until the owner confirms the new plan; then the record counts.
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "approve" in reason(reply)
    assert units.record_approval(repo, run_id, "approve", NOW + 9)
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.plan_sha == loaded(repo, run_id).plan_sha
    assert done(run_id) == {"u1"}
    assert not write(repo, run_id, str(repo / "src" / "lib.py"))


def test_units_check_flags_widened_modules(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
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


def test_non_skeleton_not_claimable_until_skeleton_merged(
    repo: Path, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def ready(at: float = NOW) -> list[str]:
        found = loaded(repo, run_id)
        approval = units.load_approval(run_id)
        return units.claimable(found, at, approval, merged_units(repo, run_id))

    assert ready() == ["u1"]
    tree = hold(repo, run_id, "u1", monkeypatch)
    assert cli.main(["units", "done", "u1"], now=NOW + 3, cwd=str(tree)) == 0
    # Done is not merged, so the rest stays closed.
    assert ready() == []
    merge(repo, run_id, "u1")
    # u3 waits for u2, its dependency.
    assert ready(NOW + 6) == ["u2"]


def test_done_status_without_a_record_holds_the_plan(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id), at=NOW + 2)
    rewrite(repo, run_id, {"status": "done"})  # by hand, not units done
    found = loaded(repo, run_id)
    approval = units.load_approval(run_id)
    assert done(run_id) == frozenset()
    assert units.claimable(found, NOW, approval, frozenset()) == []
    reply = write(repo, run_id, str(repo / "src" / "lib.py"))
    assert denied(reply)
    assert "units done" in reason(reply)
    assert any("u1" in line for line in units.units_check(repo, run_id))
    _ = prompt(repo, run_id, "looks good", at=NOW + 5)
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.skeleton_ack is None


def test_done_requires_check_pass(
    repo: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def status(unit: str) -> str:
        return next(u.status for u in loaded(repo, run_id).units if u.id == unit)

    tree = hold(repo, run_id, "u2", monkeypatch)
    _ = (tree / "ok").write_text("")
    (tree / "ok").unlink()
    code = cli.main(["units", "done", "u2"], now=NOW, cwd=str(tree))
    assert code == 1
    assert status("u2") == "todo"
    assert "u2" in capsys.readouterr().err
    assert done(run_id) == frozenset()
    _ = (tree / "ok").write_text("")
    code = cli.main(["units", "done", "u2"], now=NOW, cwd=str(tree))
    assert code == 0
    assert status("u2") == "done"
    assert done(run_id) == {"u2"}
    assert units.units_check(repo, run_id) == []
    assert cli.main(["units", "done", "nope"], now=NOW, cwd=str(tree)) == 1
    assert status("u1") == "todo"


def test_done_needs_the_live_claim_and_runs_in_its_worktree(
    repo: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Only the session holding the unit's live claim marks it done, from
    inside the claim's worktree; any other session or folder is refused."""
    _ = prompt(repo, run_id, phrase(repo, run_id))

    def finish(cwd: Path, at: float = NOW) -> tuple[int, str]:
        code = cli.main(["units", "done", "u1"], now=at, cwd=str(cwd))
        return code, capsys.readouterr().err

    _ = capsys.readouterr()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w1")
    code, err = finish(repo)
    assert code == 1
    assert "no live claim" in err
    tree = hold(repo, run_id, "u1", monkeypatch, session="w1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w2")
    code, err = finish(tree)
    assert code == 1
    assert "w1" in err
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w1")
    code, err = finish(repo)
    assert code == 1
    assert str(tree) in err
    code, err = finish(tree, at=NOW + 1201)  # the claim has expired
    assert code == 1
    assert "no live claim" in err
    assert done(run_id) == frozenset()
    # A host with no session variable (Grok) must be in a live claim's worktree.
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    code, err = finish(repo)
    assert code == 1
    assert str(tree) in err
    (tree / "src").mkdir()
    assert finish(tree / "src")[0] == 0
    assert done(run_id) == {"u1"}


def test_done_refused_while_the_plan_is_held(
    repo: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    tree = hold(repo, run_id, "u1", monkeypatch)
    plan = repo / "docs" / "plans" / "x.md"
    _ = plan.write_text(PLAN + "\nOne more line.\n")
    _ = capsys.readouterr()
    assert cli.main(["units", "done", "u1"], now=NOW, cwd=str(tree)) == 1
    assert "units init" in capsys.readouterr().err
    assert done(run_id) == frozenset()
    _ = plan.write_text(PLAN)
    assert cli.main(["units", "done", "u1"], now=NOW, cwd=str(tree)) == 0


def test_done_runs_the_approved_check_and_refuses_while_held(
    repo: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    # A check swapped for one that always passes holds the plan.
    path = units_file(repo, run_id)
    data = cast("dict[str, object]", json.loads(path.read_text()))
    cast("list[dict[str, object]]", data["units"])[1]["check"] = ["true"]
    _ = path.write_text(json.dumps(data))
    tree = hold(repo, run_id, "u2", monkeypatch)
    assert cli.main(["units", "done", "u2"], now=NOW, cwd=str(tree)) == 1
    assert "check" in capsys.readouterr().err
    assert done(run_id) == frozenset()


# ------------------------------------------------------------- tamper detection


def test_changed_units_hold_an_initially_authorized_plan(
    repo: Path, run_id: str
) -> None:
    rewrite(repo, run_id, {"modules": ["core", "proofs"]})
    assert any("modules" in line for line in units.units_check(repo, run_id))
    assert denied(write(repo, run_id, str(repo / "src" / "lib.py")))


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
    assert denied(bash(repo, run_id, "python3 -c 'x' .git/agent-ops"))
    assert denied(bash(repo, run_id, "sed -i s/core/all/ units.json"))
    scratch = f"/tmp/agent-ops/{run_id}-worker/scratchpad/scan.py"
    assert not bash(repo, run_id, f"python3 -I '{scratch}'")
    assert denied(bash(repo, run_id, f"python3 '{scratch}' > {approval}"))
    assert denied(bash(repo, run_id, f"touch agent-ops/{run_id}/marker"))
    assert not bash(repo, run_id, f"cat {units_file(repo, run_id)}")
    assert not bash(repo, run_id, "/opt/plugin/scripts/agent-ops units done u1")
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


def test_status_omits_an_approval_phrase_for_an_initial_plan(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = capsys.readouterr()
    assert cli.main(["status", run_id], now=NOW) == 0
    assert "approve " not in capsys.readouterr().out


@pytest.mark.parametrize("route", [[], ["--spawn-route"]])
def test_invalid_start_plan_leaves_no_run(
    repo: Path, route: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    plan = repo / "docs" / "plans" / "x.md"
    _ = plan.write_text("# Plan without units")
    order = handoffs.add_handoff(
        handoffs.HandoffInput("pd", "Keep building", "Build the list", run_length="8h"),
        now=NOW,
    )
    command = [
        "start",
        "--plan",
        str(plan),
        "--handoff",
        order.id,
        *route,
        "8h",
        "new work",
    ]
    assert cli.main(command, now=NOW, cwd=str(repo)) == 2
    output = capsys.readouterr()
    assert "## Units" in output.err
    assert output.out == ""
    assert not all_runs()
    assert handoffs.find_handoff(order.id) == order


def test_units_commands_use_the_calling_sessions_run(
    repo: Path, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))  # binds the session too
    other = parse_short("8h other job", NOW)
    create_run(other)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", other.id)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", CLAUDE)
    assert cli.main(["units", "check"], now=NOW, cwd=str(repo)) == 0

    start = ["start", "--plan", "docs/plans/x.md", "8h", "new work"]
    assert cli.main(start, now=NOW, cwd=str(repo)) == 0
    goals = {run.goal for run in all_runs() if run.units_repo}
    assert goals == {"parallel job", "new work"}


def test_units_restore_lifts_the_hold_and_keeps_proven_done(
    repo: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tree = hold(repo, run_id, "u1", monkeypatch)
    assert cli.main(["units", "done", "u1"], now=NOW, cwd=str(tree)) == 0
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


def test_done_record_for_another_check_does_not_count(repo: Path, run_id: str) -> None:
    _ = prompt(repo, run_id, phrase(repo, run_id))
    units.record_done(run_id, "u1", ["some", "other", "check"], NOW)
    assert done(run_id) == frozenset()
    units.record_done(run_id, "nope", ["true"], NOW)
    assert done(run_id) == frozenset()


def test_only_a_program_that_never_started_reports_not_found() -> None:
    assert make_runner("no-such-program-here")([]).returncode == 127
    ran = make_runner("printf")(["\\377"])
    assert ran.returncode not in (0, 127)


# ------------------------------------------------- a damaged approval or proof

DAMAGE = ("utf8", "json", "shape", "sha", "mode", "link")


def damage(path: Path, kind: str) -> None:
    saved = path.read_text(encoding="utf-8") if path.exists() else "{}"
    path.unlink(missing_ok=True)
    if kind == "link":
        path.symlink_to(path.with_name("nowhere"))
        return
    if kind == "sha":
        saved = json.dumps({**json.loads(saved), "units_sha": "0" * 64})
    body = {"utf8": b"\xff\xfe{", "json": b'{"a"', "shape": b"[1]"}
    _ = path.write_bytes(body.get(kind, saved.encode()))
    if kind == "mode":
        path.chmod(0)
        if os.access(path, os.R_OK):
            pytest.skip("permissions are not enforced for this user")


def contents(path: Path) -> object:
    if path.is_symlink():
        return path.readlink()
    if not path.exists():
        return None
    mode = path.stat().st_mode
    path.chmod(0o600)
    found = path.read_bytes()
    path.chmod(mode)
    return found


def init_again(repo: Path) -> int:
    return cli.main(["units", "init", "docs/plans/x.md"], now=NOW + 5, cwd=str(repo))


@pytest.mark.parametrize("kind", DAMAGE)
@pytest.mark.parametrize("state_of_units", ["present", "missing", "damaged"])
def test_units_init_never_replaces_a_damaged_approval(
    *,
    repo: Path,
    run_id: str,
    state_of_units: str,
    kind: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    units.record_done(run_id, "u1", ["true"], NOW)
    current = units_file(repo, run_id)
    if state_of_units == "missing":
        current.unlink()
    elif state_of_units == "damaged":
        _ = current.write_text("{", encoding="utf-8")
    _ = (repo / "docs" / "plans" / "x.md").write_text(
        PLAN + "\nRevised.\n", encoding="utf-8"
    )
    approval = units_store.approval_path(run_id)
    damage(approval, kind)
    files = (approval, current, units_store.done_path(run_id))
    before = [contents(path) for path in files]
    _ = capsys.readouterr()
    assert init_again(repo) == 2
    assert str(approval) in capsys.readouterr().err
    assert [contents(path) for path in files] == before


@pytest.mark.parametrize("kind", DAMAGE)
def test_first_approval_is_not_recorded_over_any_file(
    repo: Path, run_id: str, kind: str
) -> None:
    approval = units_store.approval_path(run_id)
    damage(approval, kind)
    before = contents(approval)
    expected = loaded(repo, run_id)
    assert not units.record_initial_approval(repo, run_id, expected, NOW)
    assert not units.recover_initial_approval(repo, run_id, NOW)
    assert contents(approval) == before


@pytest.mark.parametrize("kind", [k for k in DAMAGE if k != "sha"])
def test_units_done_keeps_a_damaged_proof_file(run_id: str, kind: str) -> None:
    path = units_store.done_path(run_id)
    damage(path, kind)
    before = contents(path)
    with pytest.raises(divisions.StateReadError):
        units.record_done(run_id, "u1", ["true"], NOW)
    assert contents(path) == before


@pytest.mark.parametrize("kind", DAMAGE)
def test_typed_approve_recovers_a_damaged_approval_mid_run(
    repo: Path, run_id: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner")
    change = loaded(repo, run_id)
    change.units[0].status = "claimed"
    _ = units_file(repo, run_id).write_text(
        units_codec.units_json(change), encoding="utf-8"
    )
    damage(units_store.approval_path(run_id), kind)
    assert init_again(repo) == 2
    session = load_session("owner")
    assert session is not None
    assert session.pending_plan_sha == change.plan_sha
    assert units.record_approval(repo, run_id, "approve", NOW)
    approval = units.load_approval(run_id)
    assert approval is not None
    assert approval.prompt == "approve"
    assert loaded(repo, run_id).units[0].status == "claimed"


# ------------------------------------------------- a removed approval file


def forget(run: str) -> Path:
    path = units_store.approval_path(run)
    path.unlink()
    return path


def drop_history(repo: Path, run: str) -> None:
    """What an approval from before the ledger record looks like, events pruned."""
    folder = units.units_dir(repo, run)
    assert folder is not None
    ledger.ledger_path(folder).unlink(missing_ok=True)
    paths.events_file().unlink(missing_ok=True)


@pytest.mark.parametrize("command", [["units", "init", "docs/plans/x.md"], ["claim"]])
def test_removed_approval_is_not_recorded_again_without_the_owner(
    repo: Path, run_id: str, command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner")
    path = forget(run_id)
    _ = cli.main(command, now=NOW + 5, cwd=str(repo))
    assert not path.exists()
    assert not units.recover_initial_approval(repo, run_id, NOW)


def test_owner_approve_restores_a_removed_approval_and_keeps_progress(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    run_id: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner")
    change = loaded(repo, run_id)
    change.units[0].status = "claimed"
    _ = units_file(repo, run_id).write_text(
        units_codec.units_json(change), encoding="utf-8"
    )
    path = forget(run_id)
    _ = capsys.readouterr()
    assert init_again(repo) == 0
    assert "no usable approval record" in capsys.readouterr().out
    assert not path.exists()
    assert units.record_approval(repo, run_id, "approve", NOW)
    assert loaded(repo, run_id).units[0].status == "claimed"


def test_crash_before_the_approval_is_saved_needs_the_owner(
    repo: Path, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop_history(repo, run_id)
    path = forget(run_id)

    def crash(*_: object) -> None:
        raise OSError("crash")

    monkeypatch.setattr(units_store, "save_approval", crash)
    with pytest.raises(OSError, match="crash"):
        _ = units.record_initial_approval(repo, run_id, loaded(repo, run_id), NOW)
    monkeypatch.undo()
    assert not units.recover_initial_approval(repo, run_id, NOW)
    assert not path.exists()


@pytest.mark.parametrize("evidence", ["events", "ledger", "claims", "done", "status"])
def test_an_old_run_with_other_evidence_is_not_recovered(
    repo: Path, run_id: str, evidence: str
) -> None:
    events_log = paths.events_file().read_text(encoding="utf-8")
    drop_history(repo, run_id)
    path = forget(run_id)
    folder = units.units_dir(repo, run_id)
    assert folder is not None
    if evidence == "events":
        _ = paths.events_file().write_text(events_log, encoding="utf-8")
    elif evidence == "ledger":
        ledger.append(folder, "need", NOW, text="x")
    elif evidence == "claims":
        (folder / "claims").mkdir(exist_ok=True)
        _ = (folder / "claims" / "u1.json").write_text("{}", encoding="utf-8")
    elif evidence == "done":
        units.record_done(run_id, "u1", ["true"], NOW)
    else:
        change = loaded(repo, run_id)
        change.units[0].status = "claimed"
        _ = units_file(repo, run_id).write_text(
            units_codec.units_json(change), encoding="utf-8"
        )
    assert not units.recover_initial_approval(repo, run_id, NOW)
    assert not path.exists()


def test_an_old_untouched_run_is_still_recovered(repo: Path, run_id: str) -> None:
    drop_history(repo, run_id)
    path = forget(run_id)
    assert units.recover_initial_approval(repo, run_id, NOW)
    assert path.exists()


def test_a_damaged_then_removed_approval_still_needs_the_owner(
    repo: Path, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    drop_history(repo, run_id)
    path = units_store.approval_path(run_id)
    damage(path, "json")
    _ = capsys.readouterr()
    assert init_again(repo) == 2
    told = capsys.readouterr().err
    assert "end this run and start a new one" in told
    advice = told.replace(str(path), "")  # the temporary path names this test
    assert not any(word in advice for word in ("aside", "delete", "remove"))
    path.unlink()
    assert init_again(repo) == 0
    assert not path.exists()
    assert units.record_approval(repo, run_id, "approve", NOW)


@pytest.mark.parametrize("evidence", ["done", "status"])
def test_a_changed_plan_does_not_erase_the_only_proof_of_a_start(
    repo: Path, run_id: str, evidence: str
) -> None:
    drop_history(repo, run_id)
    path = forget(run_id)
    if evidence == "done":
        units.record_done(run_id, "u1", ["true"], NOW)
    else:
        change = loaded(repo, run_id)
        change.units[0].status = "claimed"
        _ = units_file(repo, run_id).write_text(
            units_codec.units_json(change), encoding="utf-8"
        )
    _ = (repo / "docs" / "plans" / "x.md").write_text(
        PLAN.replace('["true"]', '["false"]') + "\nRevised.\n", encoding="utf-8"
    )
    assert init_again(repo) == 0
    assert not units.recover_initial_approval(repo, run_id, NOW)
    assert not path.exists()


@pytest.mark.parametrize("record", ["ledger", "events"])
def test_an_unreadable_record_is_not_taken_as_no_approval(
    repo: Path, run_id: str, record: str
) -> None:
    drop_history(repo, run_id)
    path = forget(run_id)
    folder = units.units_dir(repo, run_id)
    assert folder is not None
    target = ledger.ledger_path(folder) if record == "ledger" else paths.events_file()
    target.mkdir(parents=True)
    assert not units.recover_initial_approval(repo, run_id, NOW)
    assert not path.exists()


def _revise(repo: Path, name: str, note: str) -> Path:
    plan = repo / "docs" / "plans" / name
    _ = plan.write_text(f"{PLAN}\n{note}\n", encoding="utf-8")
    return plan


def _pending() -> str:
    session = load_session("owner")
    return "" if session is None else session.pending_plan_sha


def _init(repo: Path, name: str) -> int:
    return cli.main(["units", "init", f"docs/plans/{name}"], now=NOW + 5, cwd=str(repo))


def test_a_refused_init_of_another_plan_leaves_nothing_to_approve(
    repo: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner")
    _ = _revise(repo, "x.md", "Revised.")
    assert _init(repo, "x.md") == 0
    assert _pending()
    damage(units_store.approval_path(run_id), "json")
    _ = _revise(repo, "y.md", "Another plan.")
    _ = capsys.readouterr()
    assert _init(repo, "y.md") == 2
    assert "`approve`" not in capsys.readouterr().err
    assert not _pending()


def test_a_refused_init_names_the_plan_approve_would_cover(
    repo: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner")
    damage(units_store.approval_path(run_id), "json")
    _ = capsys.readouterr()
    assert init_again(repo) == 2
    assert "approve docs/plans/x.md" in capsys.readouterr().err
    assert _pending() == loaded(repo, run_id).plan_sha


@pytest.mark.parametrize("change", ["plan file", "units.json"])
def test_a_refused_init_does_not_offer_an_approve_that_records_nothing(
    *,
    repo: Path,
    run_id: str,
    change: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner")
    damage(units_store.approval_path(run_id), "json")
    if change == "plan file":
        _ = _revise(repo, "x.md", "Edited since units init.")
    else:
        edited = loaded(repo, run_id)
        edited.units[0].check = ["false"]
        _ = units_file(repo, run_id).write_text(
            units_codec.units_json(edited), encoding="utf-8"
        )
    _ = capsys.readouterr()
    assert init_again(repo) == 2
    assert "`approve`" not in capsys.readouterr().err
    assert not _pending()


def _spoil(path: Path, how: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    if how == "folder":
        path.mkdir()
    else:
        path.symlink_to(path.parent / "missing" / path.name)


@pytest.mark.parametrize("approval", ["kept", "removed"])
@pytest.mark.parametrize("how", ["folder", "link"])
@pytest.mark.parametrize("record", ["ledger", "events"])
def test_units_init_refuses_a_log_it_cannot_write_before_any_write(
    *,
    repo: Path,
    run_id: str,
    record: str,
    how: str,
    approval: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    drop_history(repo, run_id)
    path = units_store.approval_path(run_id)
    if approval == "removed":
        path.unlink()
    folder = units.units_dir(repo, run_id)
    assert folder is not None
    _spoil(
        ledger.ledger_path(folder) if record == "ledger" else paths.events_file(), how
    )
    _ = _revise(repo, "x.md", "Revised.")
    files = (path, units_file(repo, run_id))
    before = [contents(each) for each in files]
    _ = capsys.readouterr()
    assert init_again(repo) == 2
    assert "Cannot read and write" in capsys.readouterr().err
    assert [contents(each) for each in files] == before


def test_a_cut_short_event_line_counts_as_an_approval(repo: Path, run_id: str) -> None:
    drop_history(repo, run_id)
    path = forget(run_id)
    _ = paths.events_file().write_text(
        f'{{"run": "{run_id}", "kind": "plan-ap', encoding="utf-8"
    )
    assert not units.recover_initial_approval(repo, run_id, NOW)
    assert not path.exists()


LOST_LOGS = ["cut", "empty", "garbage", "missing", "units.json", "claims"]


def _damage_the_evidence(repo: Path, run: str, how: str) -> None:
    folder = units.units_dir(repo, run)
    assert folder is not None
    log = ledger.ledger_path(folder)
    if how == "units.json":
        log.unlink(missing_ok=True)
        _ = units_file(repo, run).write_text("{", encoding="utf-8")
    elif how == "claims":
        log.unlink(missing_ok=True)
        (folder / "claims").mkdir(exist_ok=True)
        (folder / "claims").chmod(0)
    elif how == "missing":
        log.unlink(missing_ok=True)
    else:
        texts = {"cut": '{"time": 1, "kind": "plan-a', "empty": "", "garbage": "x"}
        _ = log.write_text(texts[how], encoding="utf-8")


@pytest.mark.parametrize("command", [["units", "init", "docs/plans/x.md"], ["claim"]])
@pytest.mark.parametrize("how", LOST_LOGS)
def test_a_started_run_with_unreadable_evidence_needs_the_owner(
    *,
    repo: Path,
    run_id: str,
    how: str,
    command: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "worker")
    drop_history(repo, run_id)
    path = forget(run_id)
    _damage_the_evidence(repo, run_id, how)
    _ = cli.main(command, now=NOW + 5, cwd=str(repo))
    assert not path.exists()


@pytest.mark.parametrize("how", ["cut", "empty", "claims", "units.json"])
def test_first_approval_is_refused_over_leftover_evidence(
    repo: Path, run_id: str, how: str
) -> None:
    expected = loaded(repo, run_id)
    drop_history(repo, run_id)
    path = forget(run_id)
    _damage_the_evidence(repo, run_id, how)
    assert not units.record_initial_approval(repo, run_id, expected, NOW)
    assert not path.exists()


def test_a_repeat_init_finishes_one_that_stopped_after_the_approval(
    repo: Path, run_id: str
) -> None:
    record = load_run(run_id)
    assert record is not None
    record.units_repo = None
    create_run(record)
    assert init_again(repo) == 0
    after = load_run(run_id)
    assert after is not None
    assert after.units_repo == str(repo)


def test_approve_that_would_record_nothing_is_not_offered_and_says_why(
    repo: Path, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    forget(run_id)
    edited = loaded(repo, run_id)
    edited.units[0].check = ["false"]
    _ = units_file(repo, run_id).write_text(
        units_codec.units_json(edited), encoding="utf-8"
    )
    held = write(repo, run_id, str(repo / "a.txt"))
    assert "units.json differs" in held
    assert "confirmation: approve" not in held
    assert "units.json differs" in prompt(repo, run_id, "approve")


def test_a_damaged_session_with_no_run_is_paused_told_and_resumable(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr(hook, "send_line", lambda line: told.append(line) is None)
    path = paths.session_file("00000000-0000-4000-8000-000000000001")
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("{", encoding="utf-8")
    assert str(path) in write(repo, "r-none", str(repo / "a.txt"))
    assert str(path) in write(repo, "r-none", str(repo / "b.txt"))
    assert [str(path) in line for line in told] == [True]
    # One pass to write what is left undone, then the pane may stop.
    assert '"block"' in send("claude-stop.json", repo, "r-none")
    assert '"continue": false' in send("claude-stop.json", repo, "r-none")
    _ = prompt(repo, "r-none", "carry on")
    assert write(repo, "r-none", str(repo / "a.txt")) == ""


@pytest.mark.parametrize("status", ["running", "paused"])
def test_a_damaged_session_of_a_run_is_held_by_the_run_alone(
    repo: Path, run_id: str, status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr(hook, "send_line", lambda line: told.append(line) is None)
    record = load_run(run_id)
    assert record is not None
    session = "00000000-0000-4000-8000-000000000001"
    record.status, record.sessions = status, [session]
    create_run(record)
    path = paths.session_file(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("{", encoding="utf-8")
    reply = write(repo, run_id, str(repo / "docs" / "note.txt"))
    assert ("could not be read" in reply) is (status == "paused")
    found = load_session(session)
    assert found is not None
    assert found.run_id == run_id
    assert not told


SESSION = "00000000-0000-4000-8000-000000000001"


def test_approve_in_a_session_that_has_not_shown_the_plan_says_what_to_do(
    repo: Path, run_id: str
) -> None:
    forget(run_id)
    said = prompt(repo, run_id, "approve")
    assert "agent-ops units init docs/plans/x.md" in said
    assert "type `approve` again" in said
    assert not units_store.approval_path(run_id).exists()
    assert prompt(repo, run_id, "please approve the colour") == ""


def test_approve_with_no_plan_waiting_stays_silent(repo: Path, run_id: str) -> None:
    assert prompt(repo, run_id, "approve") == ""


def test_tick_says_why_it_holds(repo: Path, run_id: str) -> None:
    forget(run_id)
    record = load_run(run_id)
    assert record is not None
    said = dispatch.tick_summary(record, NOW + 5, dispatch.TickOptions(dry_run=True))
    assert "no usable approval record" in said


def test_an_unapproved_refusal_gives_the_next_steps() -> None:
    said = claims.refusal_text("r-1", "u1", "unapproved")
    assert "agent-ops units init <plan>" in said
    assert "`approve`" in said


def _paused_run(run_id: str, *, sessions: list[str]) -> Path:
    record = load_run(run_id)
    assert record is not None
    record.status, record.sessions = "paused", sessions
    create_run(record)
    return paths.run_dir(run_id) / "run.json"


def _unreadable(path: Path) -> None:
    path.chmod(0)
    if os.access(path, os.R_OK):
        pytest.skip("permissions are not enforced for this user")


@pytest.mark.parametrize("known", [True, False])
def test_an_unreadable_paused_run_still_holds_its_session(
    repo: Path, run_id: str, known: bool
) -> None:
    """``known``: the session was bound before the run file could not be read."""
    record = _paused_run(run_id, sessions=[SESSION] if known else [])
    if known:
        with runs.locked_session(SESSION) as state:
            state.run_id = run_id
    _unreadable(record)
    target = str(repo / "docs" / "note.txt")
    assert "cannot be read" in write(repo, run_id, target)
    record.chmod(0o600)
    assert '"deny"' in write(repo, run_id, target)
    found = load_session(SESSION)
    assert found is not None
    assert found.run_id == run_id


def test_a_session_file_that_cannot_be_read_is_held_kept_and_told_once(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr(hook, "send_line", lambda line: told.append(line) is None)
    with runs.locked_session(SESSION) as state:
        state.agents = 7
    path = paths.session_file(SESSION)
    _unreadable(path)
    target = str(repo / "a.txt")
    assert str(path) in write(repo, "r-none", target)
    assert str(path) in write(repo, "r-none", target)
    assert '"continue": false' in send("claude-stop.json", repo, "r-none")
    assert len(told) == 1
    path.chmod(0o600)
    found = load_session(SESSION)
    assert found is not None
    assert found.agents == 7
    assert write(repo, "r-none", target) == ""


@pytest.mark.parametrize("how", ["damaged", "unreadable"])
def test_resume_says_a_session_file_cannot_be_used(
    how: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = paths.session_file(SESSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("{", encoding="utf-8")
    if how == "unreadable":
        _unreadable(path)
    assert cli.main(["resume", SESSION], now=NOW) == 1
    said = capsys.readouterr().err
    assert str(path) in said
    assert ("damaged" if how == "damaged" else "cannot be read") in said
    assert "prompt" in said or "read access" in said
