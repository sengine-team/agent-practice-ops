"""Offline plan measurements and scope reports."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest
from _claims_helpers import GIT, NOW, PLAN, git, isolate_claims_state, make_run
from agent_ops import (
    briefs,
    build_reports,
    cli,
    config,
    dispatch_worktree_store,
    garden_plan_reports,
    integration,
    ledger,
    paths,
    plan_report,
    sprawl_api,
    units,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_scoped_tip_verdict_and_garden_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = isolate_claims_state(tmp_path, monkeypatch)
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)
    setup = make_run(tmp_path, monkeypatch)
    root = paths.state_dir()
    repo = setup.repo
    base = git(repo, "rev-parse", "HEAD")
    _ = git(repo, "mv", "src/core/a.py", "guide.md")
    _ = git(repo, "commit", "-qm", "rename")
    head = git(repo, "rev-parse", "HEAD")
    rec = dispatch_worktree_store.DispatchWorktree(
        "d-scope",
        "agent-practice",
        str(repo),
        str(repo),
        "topic",
        base,
        "worker",
        NOW,
        scope="docs-only",
    )
    for _ in range(2):
        build_reports.observe(rec, head, GIT, root)
    checks = ledger.read(root / "scope-checks")
    assert [e.kind for e in checks] == ["scope-check", "scope-delivered"]
    assert checks[0].fields["outside"] == [
        {"path": "src/core/a.py", "reason": "not-docs"}
    ]
    assert len(briefs.list_briefs(state_dir=root)) == 1
    assert (
        config.Config(default_mode="enforce", modes={"build-scope": "enforce"}).mode(
            "build-scope"
        )
        == "observe"
    )
    now = checks[0].time + 1
    argv = ["scope", "verdict", "d-scope", "--tip", head]
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "worker")
    assert cli.main([*argv, "correct"], now=now) == 1
    for key in (
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_RUNS_MODE",
        "AGENT_OPS_MODE",
        "AGENT_OPS_DIVISION",
        "AGENT_RUNS_DIVISION",
    ):
        monkeypatch.delenv(key, raising=False)
    assert cli.main([*argv, "correct"], now=now) == 0
    assert cli.main([*argv, "false"], now=now + 1) == 0
    assert "1/1 (100.0%)" in garden_plan_reports.section(now + 2, [repo], None)
    assert not garden_plan_reports.section(now + 31 * 86400, [repo], None)


def test_reconcile_uses_approval_and_disposable_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = isolate_claims_state(tmp_path, monkeypatch)
    setup = make_run(tmp_path, monkeypatch, plan=PLAN + "\n## Complexity budget\n")
    state = units.plan_state(setup.repo, setup.run)
    assert state.approval
    head = git(setup.repo, "rev-parse", "HEAD")
    assert state.approval.approval_commit == head
    _ = integration.ensure_integration(setup.repo, setup.run, GIT)
    tool = tmp_path / "sprawl"
    _ = tool.write_text("""#!/bin/sh
set -eu
test "$PWD" != "$PRIMARY"
test "$1" = plan-reconcile
printf '{"plan":"%s","base":"%s","head":"%s","rows":[],"result":"ok"}' "$2" "$4" "$6"
""")
    tool.chmod(0o700)
    monkeypatch.setenv("PRIMARY", str(setup.repo))
    monkeypatch.setattr(sprawl_api, "sprawl_command", lambda: str(tool))
    before = git(setup.repo, "worktree", "list")
    for _ in range(2):
        plan_report.reconcile(setup.repo, setup.run, state, frozenset(), NOW)
    rows = [
        row.fields for row in ledger.read(setup.folder) if row.kind == "plan-reconcile"
    ]
    assert len(rows) == 1
    assert rows[0]["result"] == "ok", rows
    assert rows[0]["base"] == head
    assert git(setup.repo, "worktree", "list") == before


@pytest.mark.parametrize(
    ("code", "expected"), [(1, "over"), (2, "not measured"), (3, "not measured")]
)
def test_exit_codes(code: int, expected: str) -> None:
    raw = json.dumps(
        {
            "plan": "a",
            "base": "b",
            "head": "c",
            "result": "over" if code == 1 else "unreadable",
            "rows": [
                {
                    "item": "lines",
                    "planned": 1,
                    "limit": 1,
                    "measured": 2,
                    "state": "over",
                }
            ]
            if code == 1
            else [],
        }
    )
    done = subprocess.CompletedProcess(
        ["sprawl"], code, "bad" if code == 2 else raw, "reason"
    )
    assert plan_report._decode(done, "a", "b", "c")["result"] == expected
