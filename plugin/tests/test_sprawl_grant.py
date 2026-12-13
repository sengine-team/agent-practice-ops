from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING, NamedTuple

import pytest
from agent_ops import briefs, cli, divisions, sprawl_approvals

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

BUDGET = "limit-weakening:module.agent_ops.parser.budget_lines->120"
EDGE = "edge:agent_ops.parser->agent_ops.tools"
EDGE_LINE = "limit-weakening:baseline:edges/agent_ops.parser -> agent_ops.tools : "
CHARTER = (
    '[[module]]\nname = "agent_ops.parser"\nbudget_lines = {budget}\n'
    "may_import = [{imports}]\n"
    '[[module]]\nname = "agent_ops.tools"\npaths = ["src/tools.py", "src/more/*.py"]\n'
    "consumers = [{consumers}]\n"
)


class Setup(NamedTuple):
    repo: Path
    briefs: dict[str, tuple[str, str]]


def _charter(
    root: Path, budget: int = 100, imports: str = "", consumers: str = ""
) -> None:
    text = CHARTER.format(budget=budget, imports=imports, consumers=consumers)
    _ = (root / "agent-practice-sprawl.toml").write_text(text, encoding="utf-8")


def _pair(repo: Path, scope: str, division: str = "practice") -> tuple[str, str]:
    decision = briefs.BriefInput(
        division, "Lead grant", scope, "decision", repo=str(repo)
    )
    opinion = briefs.BriefInput("practice", "Opinion", scope, "info", repo=str(repo))
    return briefs.add_brief(decision).id, briefs.add_brief(opinion).id


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    repo = tmp_path / "project"
    (repo / ".git").mkdir(parents=True)
    (repo / "src" / "more").mkdir(parents=True)
    _ = (repo / "src" / "more" / "extra.py").write_text("", encoding="utf-8")
    _charter(repo)
    config = tmp_path / "config" / "agent-ops"
    config.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    owner = briefs.add_brief(briefs.BriefInput("general", "Owner", "Extend", "info"))
    _ = (config / "config.toml").write_text(
        f'[divisions.practice]\nrepos = ["{repo}"]\n'
        '[[sprawl_delegations]]\ndivision = "practice"\nkinds = ["edge"]\n'
        'evidence = "b-missing"\n'
        '[[sprawl_delegations]]\ndivision = "practice"\n'
        f'kinds = ["limit-weakening", "edge"]\nevidence = "{owner.id}"\n',
        encoding="utf-8",
    )
    return Setup(repo, {scope: _pair(repo, scope) for scope in (BUDGET, EDGE)})


def _grant(setup: Setup, scope: str, pair: tuple[str, str] | None = None) -> int:
    kind, _, target = scope.partition(":")
    decision, expert = pair or setup.briefs[scope]
    args = ["decisions", "sprawl-grant", "--kind", kind, "--target", target]
    args += ["--decision", decision, "--expert", expert]
    return cli.main([*args, "--repo", str(setup.repo)])


def _rows() -> list[JsonObject]:
    return divisions.read_json_list(divisions.state_path() / "sprawl-approvals.json")


def _lines(setup: Setup, checkout: Path | None = None) -> list[str]:
    pairs = dict(sprawl_approvals.env_pairs(setup.repo, checkout or setup.repo))
    return pairs.get(sprawl_approvals.CONTEXT_ENV, "").splitlines()


def test_grant_records_rows_that_export_budget_and_edge_lines(
    setup: Setup, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _grant(setup, BUDGET) == 0
    assert _grant(setup, EDGE) == 0
    assert _grant(setup, EDGE) == 0
    assert [row["kind"] for row in _rows()] == ["limit-weakening", "edge"]
    assert "exports limit-weakening:module.agent_ops.tools.consumers=practice" in (
        capsys.readouterr().out
    )
    assert _lines(setup) == [
        f"{EDGE_LINE}src/more/extra.py=practice",
        f"{EDGE_LINE}src/tools.py=practice",
        "limit-weakening:module.agent_ops.parser.budget_lines=practice",
        "limit-weakening:module.agent_ops.parser.may_import=practice",
        "limit-weakening:module.agent_ops.tools.consumers=practice",
    ]
    assert sprawl_approvals.has_grant(setup.repo, EDGE, "practice")
    assert not sprawl_approvals.has_grant(
        setup.repo, "limit-weakening:module.agent_ops.parser.may_import", "practice"
    )


def test_grants_lapse_once_landed_and_ignore_other_changes(
    setup: Setup, tmp_path: Path
) -> None:
    assert _grant(setup, BUDGET) == 0
    assert _grant(setup, EDGE) == 0
    tree = tmp_path / "tree"
    _ = shutil.copytree(setup.repo, tree)
    _charter(tree, 130, '"agent_ops.tools", "agent_ops.other"', '"agent_ops.parser"')
    assert _lines(setup, tree) == [
        f"{EDGE_LINE}src/more/extra.py=practice",
        f"{EDGE_LINE}src/tools.py=practice",
        "limit-weakening:module.agent_ops.tools.consumers=practice",
    ]
    _charter(setup.repo, 120, '"agent_ops.tools"', '"agent_ops.parser"')
    files = ("tools.py", "more/extra.py")
    edges = {
        f"agent_ops.parser -> agent_ops.tools : src/{f}": {"value": 1} for f in files
    }
    baseline = setup.repo / ".agent-practice-sprawl" / "baseline.json"
    baseline.parent.mkdir()
    _ = baseline.write_text(
        json.dumps({"sections": {"edges": edges}}), encoding="utf-8"
    )
    assert _lines(setup) == []
    assert sprawl_approvals.has_grant(setup.repo, BUDGET, "practice")


def test_unsafe_module_paths_cannot_add_approval_lines(setup: Setup) -> None:
    assert _grant(setup, EDGE) == 0
    evil = "x=practice\nlimit-weakening:module.agent_ops.parser.external.py"
    _ = (setup.repo / "src" / "more" / evil).write_text("", encoding="utf-8")
    config = setup.repo / "agent-practice-sprawl.toml"
    text = config.read_text(encoding="utf-8").replace(
        '"src/more/*.py"]', '"src/more/*.py", "/etc/*", "../*", "a\\nb=c"]'
    )
    _ = config.write_text(text, encoding="utf-8")
    assert _lines(setup) == [
        f"{EDGE_LINE}src/more/extra.py=practice",
        f"{EDGE_LINE}src/tools.py=practice",
        "limit-weakening:module.agent_ops.parser.may_import=practice",
        "limit-weakening:module.agent_ops.tools.consumers=practice",
    ]


@pytest.mark.parametrize(
    ("scope", "reason"),
    [
        ("edge:agent_ops.parser->requests", "third-party"),
        ("edge:agent_ops.new->agent_ops.tools", "new modules"),
        ("edge:agent_ops.parser->agent_ops.parser", "<from>-><to>"),
        ("edge:agent_ops.parser->agent_ops.tools->agent_ops.x", "<from>-><to>"),
        ("limit-weakening:317b4d03e13c", "digests"),
        ("limit-weakening:module.agent_ops.parser.budget_lines", "digests"),
        ("limit-weakening:module.agent_ops.new.budget_lines->90", "new modules"),
        ("limit-weakening:module.agent_ops.parser.external", "digests"),
    ],
)
def test_grant_refuses_owner_tier_targets(
    setup: Setup, scope: str, reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _grant(setup, scope, _pair(setup.repo, scope)) == 1
    assert reason in capsys.readouterr().err
    assert _rows() == []


def test_grant_refuses_unproven_evidence(
    setup: Setup, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edge_decision, edge_expert = setup.briefs[EDGE]
    budget_decision, _ = setup.briefs[BUDGET]
    assert _grant(setup, BUDGET, _pair(setup.repo, BUDGET, division="household")) == 1
    assert _grant(setup, BUDGET, (budget_decision, "b-missing")) == 1
    assert _grant(setup, BUDGET, (budget_decision, edge_expert)) == 1
    assert _grant(setup, BUDGET, (edge_decision, edge_expert)) == 1
    assert _grant(setup, BUDGET, _pair(tmp_path / "elsewhere", BUDGET)) == 1
    lines = capsys.readouterr().err.splitlines()
    assert [line.split(" must ")[0].removeprefix("agent-ops: ") for line in lines] == [
        "refused: decision",
        "refused: expert opinion",
        "refused: expert opinion",
        "refused: decision",
        "refused: decision",
    ]
    assert _rows() == []


def test_grant_refuses_workers_and_worktrees(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = setup.repo / ".worktrees" / "unit"
    tree.mkdir(parents=True)
    _ = (tree / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    decision, expert = setup.briefs[BUDGET]
    args = ["decisions", "sprawl-grant", "--kind", "limit-weakening", "--target"]
    args += [BUDGET.partition(":")[2], "--decision", decision, "--expert", expert]
    assert cli.main([*args, "--repo", str(tree)]) == 1
    assert "is not the main checkout" in capsys.readouterr().err
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-1")
    assert _grant(setup, BUDGET) == 1
    assert "worker sessions cannot" in capsys.readouterr().err
    assert _rows() == []


def test_hand_written_row_outside_remit_exports_nothing(setup: Setup) -> None:
    config = divisions.config_path()
    text = config.read_text(encoding="utf-8")
    _ = config.write_text(
        text.replace('"limit-weakening", "edge"', '"edge"'), encoding="utf-8"
    )
    assert _grant(setup, BUDGET) == 1
    decision, expert = setup.briefs[BUDGET]
    row = {"repo": str(setup.repo), "overseer": "practice", "kind": "limit-weakening"}
    row |= {"target": BUDGET.partition(":")[2], "verdict": "approve"}
    row |= {"decision": decision, "expert_opinion": expert, "delegation": "b-missing"}
    divisions.write_json_list(divisions.state_path() / "sprawl-approvals.json", [row])
    assert not sprawl_approvals.env_pairs(setup.repo, setup.repo)
