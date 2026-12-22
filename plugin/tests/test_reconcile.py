"""CLI regressions for reconciling a commit already on the target branch."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _unit_integration_helpers import GIT, NOW, entries, git, make_run, status_of
from _unit_integration_helpers import state as state
from agent_ops import briefs, cli, dispatch, ledger
from agent_ops.integration import ensure_integration, merged_units
from agent_ops.runs import load_run

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_reconcile_landing_checks_evidence_and_leaves_run_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    base = ensure_integration(setup.repo, setup.run, GIT).base
    _ = (setup.repo / "src/core/a.py").write_text("external change\n")
    _ = git(setup.repo, "commit", "-qam", "external change")
    commit = git(setup.repo, "rev-parse", "HEAD")
    off_branch = git(
        setup.repo, "commit-tree", f"{commit}^{{tree}}", "-p", base, "-m", "off branch"
    )

    def receipt_for(unit: str, command: str = "just ci") -> str:
        return briefs.add_brief(
            briefs.BriefInput(
                "test",
                "Gate receipt",
                f"Gate passed for {setup.run}/{unit} at {commit}: {command}",
                severity="info",
                repo="repo",
                run_id=setup.run,
            ),
            now=NOW + 1,
        ).id

    receipt_id = receipt_for("a")
    wrong_scope = receipt_for("b")
    wrong_gate = receipt_for("a", "true")

    def reconcile(unit: str, sha: str, brief_id: str = receipt_id) -> int:
        return cli.main(
            ["reconcile-landing", setup.run, unit, sha, "--receipt", brief_id],
            now=NOW + 2,
            cwd=str(setup.repo),
        )

    before = ledger.read(setup.folder)
    assert reconcile("b", commit) == 1
    assert "does not cover b" in capsys.readouterr().err
    assert reconcile("b", commit, wrong_scope) == 1
    assert "approved unit's scope" in capsys.readouterr().err
    assert reconcile("a", commit, wrong_gate) == 1
    assert "does not cover a" in capsys.readouterr().err
    assert reconcile("a", off_branch) == 1
    assert "not an ancestor" in capsys.readouterr().err
    assert ledger.read(setup.folder) == before

    assert reconcile("a", commit[:12]) == 0
    assert reconcile("a", commit) == 0
    assert "already reconciled" in capsys.readouterr().out
    assert [entry.fields["commit"] for entry in entries(setup, ledger.MERGED)] == [
        commit
    ]
    assert git(setup.repo, "rev-parse", setup.integration) == base
    assert status_of(setup, "a") == "todo"
    assert dispatch.tick(setup.repo, setup.run, NOW + 3).external_hold
    run = load_run(setup.run)
    assert run is not None
    assert run.status == "running"

    assert merged_units(setup.repo, setup.run, include_external=True) == {"a"}
    _ = git(setup.repo, "reset", "--hard", base)
    assert not merged_units(setup.repo, setup.run, include_external=True)
