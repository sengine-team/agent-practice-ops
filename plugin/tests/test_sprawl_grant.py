from __future__ import annotations

import datetime
import json
import shutil
import subprocess
from typing import TYPE_CHECKING, NamedTuple

import pytest
from agent_ops import (
    briefs,
    cli,
    divisions,
    sprawl_approvals,
    sprawl_exports,
    sprawl_grant,
    sprawl_repo,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

BUDGET = "limit-weakening:module.agent_ops.parser.budget_lines->120"
EDGE = "edge:agent_ops.parser->agent_ops.tools"
SPLIT = "new-module:agent_ops.big->agent_ops.big_part"
CAPABILITY = "capability:agent_ops.parser->subprocess"
ACCEPTED = "accepted-cap:guardrails.max_accepted->25"
EXT_DEP = "external-dep:agent_ops.parser->requests"
EXT_CHECK = "external-dep beats-custom=true license=compatible health=ok spend=0"
EDGE_LINE = "limit-weakening:baseline:edges/agent_ops.parser -> agent_ops.tools : "


class Setup(NamedTuple):
    repo: Path
    briefs: dict[str, tuple[str, str]]


def _charter(
    root: Path,
    budget: int = 100,
    imports: str = "",
    consumers: str = "",
    *,
    caps: str = "",
    ext: str = "",
    big_budget: int = 2600,
    extra: str = "",
) -> None:
    text = (
        f'[[module]]\nname = "agent_ops.parser"\npaths = ["src/parser.py"]\nbudget_lines = {budget}\n'
        f"capabilities = [{caps}]\nexternal = [{ext}]\nmay_import = [{imports}]\n"
        f'[[module]]\nname = "agent_ops.tools"\npaths = ["src/tools.py", "src/more/*.py"]\n'
        f"consumers = [{consumers}]\n"
        f'[[module]]\nname = "agent_ops.big"\npaths = ["src/big_a.py", "src/big_b.py"]\n'
        f"budget_lines = {big_budget}\ncapabilities = []\nexternal = []\nmay_import = []\n{extra}"
    )
    _ = (root / "agent-practice-sprawl.toml").write_text(text, encoding="utf-8")


def _pair(
    repo: Path, scope: str, division: str = "practice", expert_note: str = ""
) -> tuple[str, str]:
    decision = briefs.BriefInput(
        division, "Lead grant", scope, "decision", repo=str(repo)
    )
    body = f"{scope}\n{expert_note}" if expert_note else scope
    opinion = briefs.BriefInput("practice", "Opinion", body, "info", repo=str(repo))
    return briefs.add_brief(decision).id, briefs.add_brief(opinion).id


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    repo = tmp_path / "project"
    (repo / ".git").mkdir(parents=True)
    (repo / "src" / "more").mkdir(parents=True)
    for rel in ("parser.py", "big_a.py", "big_b.py", "more/extra.py"):
        _ = (repo / "src" / rel).write_text("x = 1\n", encoding="utf-8")
    _charter(repo)
    config = tmp_path / "config" / "agent-ops"
    config.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    owner = briefs.add_brief(briefs.BriefInput("general", "Owner", "Extend", "info"))
    kinds = '["limit-weakening", "edge", "new-module", "capability", "accepted-cap", "external-dep"]'
    _ = (config / "config.toml").write_text(
        f'[divisions.practice]\nrepos = ["{repo}"]\n[[sprawl_delegations]]\ndivision = "practice"\n'
        f'kinds = ["edge"]\nevidence = "b-missing"\n[[sprawl_delegations]]\ndivision = "practice"\n'
        f'kinds = {kinds}\nevidence = "{owner.id}"\n',
        encoding="utf-8",
    )
    pairs = {s: _pair(repo, s) for s in (BUDGET, EDGE, SPLIT, CAPABILITY, ACCEPTED)}
    pairs[EXT_DEP] = _pair(repo, EXT_DEP, expert_note=EXT_CHECK)
    return Setup(repo, pairs)


@pytest.fixture
def tree(setup: Setup, tmp_path: Path) -> Path:
    return shutil.copytree(setup.repo, tmp_path / "tree")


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
    assert (
        "exports limit-weakening:module.agent_ops.tools.consumers=practice"
        in capsys.readouterr().out
    )
    assert _lines(setup) == [
        f"{EDGE_LINE}src/more/extra.py=practice",
        f"{EDGE_LINE}src/tools.py=practice",
        'limit-weakening:charter-import:residual:["agent_ops.parser", "agent_ops.tools"]=practice',
        "limit-weakening:module.agent_ops.parser.budget_lines=practice",
        "limit-weakening:module.agent_ops.parser.may_import=practice",
        "limit-weakening:module.agent_ops.tools.consumers=practice",
    ]
    assert sprawl_approvals.has_grant(setup.repo, EDGE, "practice")
    assert not sprawl_approvals.has_grant(
        setup.repo, "limit-weakening:module.agent_ops.parser.may_import", "practice"
    )


def test_landed_grants_leave_only_edge_residual(setup: Setup, tree: Path) -> None:
    assert _grant(setup, BUDGET) == 0
    assert _grant(setup, EDGE) == 0
    _charter(tree, 130, '"agent_ops.tools", "agent_ops.other"', '"agent_ops.parser"')
    assert _lines(setup, tree) == [
        f"{EDGE_LINE}src/more/extra.py=practice",
        f"{EDGE_LINE}src/tools.py=practice",
        'limit-weakening:charter-import:residual:["agent_ops.parser", "agent_ops.tools"]=practice',
        "limit-weakening:module.agent_ops.tools.consumers=practice",
    ]
    _charter(setup.repo, 120, '"agent_ops.tools"', '"agent_ops.parser"')
    edges = {
        f"agent_ops.parser -> agent_ops.tools : src/{f}": {"value": 1}
        for f in ("tools.py", "more/extra.py")
    }
    (d := setup.repo / ".agent-practice-sprawl").mkdir()
    _ = (d / "baseline.json").write_text(
        json.dumps({"sections": {"edges": edges}}), "utf-8"
    )
    assert _lines(setup) == [
        'limit-weakening:charter-import:residual:["agent_ops.parser", "agent_ops.tools"]=practice',
    ]
    assert sprawl_approvals.has_grant(setup.repo, BUDGET, "practice")


@pytest.mark.parametrize("extra", ["", ', "agent_ops.other"'])
def test_edge_grants_cover_charter_additions(
    setup: Setup, tree: Path, extra: str
) -> None:
    assert _grant(setup, EDGE) == 0
    for s in (
        "edge:agent_ops.parser->agent_ops.big",
        "edge:agent_ops.big->agent_ops.tools",
    ):
        assert _grant(setup, s, _pair(setup.repo, s)) == 0
    imports = f'"agent_ops.tools", "agent_ops.big"{extra}'
    consumers = f'"agent_ops.parser", "agent_ops.big"{extra}'
    _charter(tree, imports=imports, consumers=consumers)
    keys = {
        "limit-weakening:module.agent_ops.parser.may_import=practice",
        "limit-weakening:module.agent_ops.tools.consumers=practice",
    }
    assert keys.intersection(_lines(setup, tree)) == (set() if extra else keys)


def test_unsafe_module_paths_cannot_add_approval_lines(setup: Setup) -> None:
    assert _grant(setup, EDGE) == 0
    evil = "x=practice\nlimit-weakening:module.agent_ops.parser.external.py"
    _ = (setup.repo / "src" / "more" / evil).write_text("", encoding="utf-8")
    cfg = setup.repo / "agent-practice-sprawl.toml"
    old, new = '"src/more/*.py"]', '"src/more/*.py", "/etc/*", "../*", "a\\nb=c"]'
    _ = cfg.write_text(cfg.read_text("utf-8").replace(old, new), "utf-8")
    assert _lines(setup) == [
        f"{EDGE_LINE}src/more/extra.py=practice",
        f"{EDGE_LINE}src/tools.py=practice",
        'limit-weakening:charter-import:residual:["agent_ops.parser", "agent_ops.tools"]=practice',
        "limit-weakening:module.agent_ops.parser.may_import=practice",
        "limit-weakening:module.agent_ops.tools.consumers=practice",
    ]


def test_edge_lines_keep_residual_after_allowlists_land(setup: Setup) -> None:
    _charter(setup.repo, imports='"agent_ops.tools"', consumers='"agent_ops.parser"')
    target = EDGE.removeprefix("edge:")
    lines = sprawl_exports.edge_lines((target,), (setup.repo, setup.repo), "practice")
    assert lines == (
        'limit-weakening:charter-import:residual:["agent_ops.parser", "agent_ops.tools"]=practice',
        f"{EDGE_LINE}src/more/extra.py=practice",
        f"{EDGE_LINE}src/tools.py=practice",
    )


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
        ("limit-weakening:guardrails.max_accepted->25", "digests"),
        ("new-module:agent_ops.tools", "already exists"),
        ("new-module:tests", "reserved module"),
        ("new-module:bad name", "is not <module>"),
        ("new-module:agent_ops.parser->agent_ops.tools", "already exists"),
        ("new-module:agent_ops.ghost->agent_ops.part", "new modules"),
        ("new-module:agent_ops.big->tests", "reserved module"),
        ("capability:agent_ops.parser->requests", "third-party"),
        ("capability:agent_ops.ghost->subprocess", "new modules"),
        ("accepted-cap:guardrails.max_exceptions->30", "other guardrails"),
        ("accepted-cap:guardrails.max_expiry_days->120", "other guardrails"),
        ("accepted-cap:317b4d03e13c", "other guardrails"),
        ("external-dep:agent_ops.ghost->requests", "third-party"),
        ("external-dep:agent_ops.parser->agent_ops.tools", "use edge"),
        ("external-dep:agent_ops.parser->tests", "reserved module"),
    ],
)
def test_grant_refuses_owner_tier_targets(
    setup: Setup, scope: str, reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    note = EXT_CHECK if scope.startswith("external-dep:") else ""
    assert _grant(setup, scope, _pair(setup.repo, scope, expert_note=note)) == 1
    assert reason in capsys.readouterr().err
    assert _rows() == []


def test_external_dep_requires_expert_attestation_and_zero_spend(
    setup: Setup, tree: Path
) -> None:
    bad = (
        ("=true", "=false"),
        ("=compatible", "=gpl"),
        ("=ok", "=stale"),
        ("=0", "=paid"),
    )
    for note in ("", *(EXT_CHECK.replace(a, b) for a, b in bad)):
        assert _grant(setup, EXT_DEP, _pair(setup.repo, EXT_DEP, expert_note=note)) == 1
    assert _rows() == []
    assert _grant(setup, EXT_DEP) == 0
    expected = ["limit-weakening:module.agent_ops.parser.external=practice"]
    assert _lines(setup) == expected
    _charter(tree, ext='"requests"')
    assert _lines(setup, tree) == expected
    _charter(tree, ext='"requests", "httpx"')
    assert _lines(setup, tree) == []
    _charter(setup.repo, ext='"requests"')
    assert _lines(setup) == []
    scoped = "external-dep:agent_ops.parser->@types/node"
    assert _grant(setup, scoped, _pair(setup.repo, scoped, expert_note=EXT_CHECK)) == 0


def test_new_module_split_allows_any_size_and_checks_clean_split(
    setup: Setup, tree: Path
) -> None:
    _charter(setup.repo, big_budget=800)
    assert _grant(setup, SPLIT) == 0
    expected = [
        f"limit-weakening:module.agent_ops.{x}=practice"
        for x in ("big.split", "big_part.budget_lines")
    ]
    assert _lines(setup) == expected
    child = (
        '[[module]]\nname = "agent_ops.big_part"\npaths = ["src/big_b.py"]\n'
        'budget_lines = 400\ncapabilities = []\nexternal = []\nmay_import = ["agent_ops.big"]\n'
    )
    _charter(tree, big_budget=400, extra=child)
    assert _lines(setup, tree) == expected
    bad_children = (
        child.replace("capabilities = []", 'capabilities = ["subprocess"]'),
        child.replace("external = []", 'external = ["requests"]'),
        child.replace('"agent_ops.big"]', '"agent_ops.tools"]'),
        child.replace('"src/big_b.py"]', '"src/big_b.py", "src/future/**"]'),
        f'{child}[[module.exceptions]]\nimport = "x"\nreason = "r"\nexpires = "2027-01-01"\n',
    )
    for bad in bad_children:
        _charter(tree, big_budget=400, extra=bad)
        assert _lines(setup, tree) == []
    _charter(tree, big_budget=600, extra=child)
    assert _lines(setup, tree) == []
    only_child = child.replace('"src/big_b.py"]', '"src/big_a.py", "src/big_b.py"]')
    _ = (tree / "agent-practice-sprawl.toml").write_text(only_child, "utf-8")
    assert _lines(setup, tree) == []
    _charter(tree, big_budget=400, extra=child)
    _ = (tree / "src" / "big_b.py").write_text("x = 2\n", encoding="utf-8")
    assert _lines(setup, tree) == []
    _ = (tree / "src" / "big_b.py").write_text("x = 1\n", encoding="utf-8")
    _ = (tree / "src" / "added.py").write_text("y = 1\n", encoding="utf-8")
    _charter(tree, big_budget=400, extra=child.replace("src/big_b.py", "src/added.py"))
    assert _lines(setup, tree) == []
    _ = (setup.repo / "agent-practice-sprawl.toml").write_text("", encoding="utf-8")
    assert sprawl_exports.sprawl_lines(f"{SPLIT}=practice", setup.repo, tree) == ()
    _charter(setup.repo, big_budget=400, extra=child)
    assert _lines(setup) == []
    fresh = "new-module:agent_ops.fresh"
    assert _grant(setup, fresh, _pair(setup.repo, fresh)) == 0
    assert sprawl_approvals.has_grant(setup.repo, fresh, "practice")
    want = ["limit-weakening:module.agent_ops.fresh.budget_lines=practice"]
    assert _lines(setup) == want
    new_mod = '[[module]]\nname = "agent_ops.fresh"\npaths = ["src/fresh.py"]\nbudget_lines = 200\n'
    _charter(tree, big_budget=400, extra=child + new_mod + "external = []\n")
    assert _lines(setup, tree) == want
    for bad_ext in ("", 'external = ["requests"]\n', 'external = "requests"\n'):
        _charter(tree, big_budget=400, extra=child + new_mod + bad_ext)
        assert _lines(setup, tree) == []
    _charter(setup.repo, big_budget=400, extra=child + new_mod + "external = []\n")
    assert _lines(setup) == []


def test_capability_grant_requires_matching_existing_code(
    setup: Setup, tree: Path
) -> None:
    assert _grant(setup, CAPABILITY) == 0
    expected = ["limit-weakening:module.agent_ops.parser.capabilities=practice"]
    assert _lines(setup) == expected
    _charter(tree, caps='"subprocess"')
    assert _lines(setup, tree) == expected
    _charter(tree, caps='"subprocess", "network"')
    assert _lines(setup, tree) == []
    _charter(tree, caps='"subprocess"')
    _ = (tree / "src" / "parser.py").write_text("import subprocess\n", encoding="utf-8")
    assert _lines(setup, tree) == []
    _ = (tree / "src" / "parser.py").write_text("x = 1\n", encoding="utf-8")
    _ = (tree / "src" / "more" / "with space.py").write_text("z = 1\n", "utf-8")
    toml_tree = tree / "agent-practice-sprawl.toml"
    old_p, new_p = (
        'paths = ["src/parser.py"]',
        'paths = ["src/parser.py", "src/more/*.py"]',
    )
    _ = toml_tree.write_text(
        toml_tree.read_text("utf-8").replace(old_p, new_p), "utf-8"
    )
    assert _lines(setup, tree) == []
    _charter(setup.repo, caps='"subprocess"')
    assert _lines(setup) == []


def test_accepted_cap_requires_all_added_edges_within_90_days(
    setup: Setup, tree: Path
) -> None:
    assert _grant(setup, ACCEPTED) == 0
    expected = ["limit-weakening:guardrails.max_accepted=practice"]
    assert _lines(setup) == expected
    _charter(tree, extra="[guardrails]\nmax_accepted = 25\n")
    today = datetime.datetime.now().astimezone().date()
    ok_exp = (today + datetime.timedelta(days=90)).isoformat()
    late_exp = (today + datetime.timedelta(days=91)).isoformat()
    base = tree / ".agent-practice-sprawl" / "baseline.json"
    base.parent.mkdir()
    edge = {"accepted": today.isoformat(), "expires": ok_exp, "value": 1}
    _ = base.write_text(json.dumps({"sections": {"edges": {"a->b": edge}}}), "utf-8")
    assert _lines(setup, tree) == expected
    for sections in (
        {"edges": {"a->b": {**edge, "expires": late_exp}}},
        {"edges": {"a->b": {"accepted": today.isoformat(), "value": 1}}},
        {"functions": {"f": edge}},
    ):
        _ = base.write_text(json.dumps({"sections": sections}), "utf-8")
        assert _lines(setup, tree) == []
    _ = base.write_text(json.dumps({"sections": {"edges": {"a->b": edge}}}), "utf-8")
    _charter(tree, extra="[guardrails]\nmax_accepted = 26\n")
    assert _lines(setup, tree) == []
    _charter(tree, extra="[guardrails]\nmax_accepted = 25\nmax_expiry_days = 120\n")
    assert _lines(setup, tree) == []
    _charter(setup.repo, extra="[guardrails]\nmax_accepted = 25\n")
    assert _lines(setup) == []


def test_grant_refuses_unproven_evidence(
    setup: Setup, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edge_decision, edge_expert = setup.briefs[EDGE]
    budget_decision, _ = setup.briefs[BUDGET]
    assert _grant(setup, BUDGET, _pair(setup.repo, BUDGET, division="homelab")) == 1
    assert _grant(setup, BUDGET, (budget_decision, "b-missing")) == 1
    assert _grant(setup, BUDGET, (budget_decision, edge_expert)) == 1
    assert _grant(setup, BUDGET, (edge_decision, edge_expert)) == 1
    assert _grant(setup, BUDGET, _pair(tmp_path / "elsewhere", BUDGET)) == 1
    lines = capsys.readouterr().err.splitlines()
    d, e = "decision brief", "expert opinion"
    assert [line.split(": ")[2] for line in lines] == [d, e, e, d, d]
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
    cfg = divisions.config_path()
    _ = cfg.write_text(
        cfg.read_text("utf-8").replace('"limit-weakening", "edge"', '"edge"'), "utf-8"
    )
    assert _grant(setup, BUDGET) == 1
    decision, expert = setup.briefs[BUDGET]
    row = {"repo": str(setup.repo), "overseer": "practice", "kind": "limit-weakening"}
    row |= {"target": BUDGET.partition(":")[2], "verdict": "approve"}
    row |= {"decision": decision, "expert_opinion": expert, "delegation": "b-missing"}
    divisions.write_json_list(divisions.state_path() / "sprawl-approvals.json", [row])
    assert not sprawl_approvals.env_pairs(setup.repo, setup.repo)


def _mods(setup: Setup, tree: Path) -> list[str]:
    return [x for x in _lines(setup, tree) if x.startswith("limit-weakening:module.")]


def test_new_module_under_catch_all_exports_split_only_for_new_files(
    setup: Setup, tree: Path
) -> None:
    misc = '[[module]]\nname = "agent_ops.misc"\npaths = ["src/misc/**"]\nbudget_lines = 50\nconsumers = []\n'
    (setup.repo / "src" / "misc").mkdir()
    _ = (setup.repo / "src" / "misc" / "old.py").write_text("x = 1\n", "utf-8")
    _charter(setup.repo, extra=misc)
    scope = "new-module:agent_ops.carved"
    assert _grant(setup, scope, _pair(setup.repo, scope)) == 0
    edge = "edge:agent_ops.tools->agent_ops.carved"
    assert _grant(setup, edge, _pair(setup.repo, edge)) == 0
    for bad in (
        "edge:agent_ops.ghost->agent_ops.carved",
        "edge:agent_ops.tools->agent_ops.nope",
    ):
        assert _grant(setup, bad, _pair(setup.repo, bad)) == 1
    other = _pair(setup.repo, edge, division="other")
    assert _grant(setup, edge, other) == 1
    tree = shutil.copytree(setup.repo, tree.parent / "tree2")
    (tree / "src" / "misc" / "carved").mkdir()
    _ = (tree / "src" / "misc" / "carved" / "a.py").write_text("y = 1\n", "utf-8")
    child = '[[module]]\nname = "agent_ops.carved"\npaths = ["src/misc/carved/**"]\nbudget_lines = 30\nexternal = []\n'
    _charter(tree, extra=misc + child + 'consumers = ["agent_ops.tools"]\n')
    split = [
        "limit-weakening:module.agent_ops.carved.budget_lines=practice",
        "limit-weakening:module.agent_ops.carved.consumers=practice",
        "limit-weakening:module.agent_ops.misc.split=practice",
    ]
    assert _mods(setup, tree) == split
    plain = split[:1]
    _charter(tree, extra=misc + child + 'consumers = ["agent_ops.parser"]\n')
    assert _mods(setup, tree) == [split[0], split[2]]
    _charter(tree, extra=misc.replace("50", "60") + child)
    assert _mods(setup, tree) == plain
    _charter(tree, extra=misc + child.replace("carved/**", "**"))
    assert _mods(setup, tree) == plain
    _charter(tree, extra=misc + child)
    (tree / "src" / "misc" / "old.py").rename(
        tree / "src" / "misc" / "carved" / "old.py"
    )
    assert _mods(setup, tree) == plain
    (tree / "src" / "misc" / "carved" / "old.py").rename(
        tree / "src" / "misc" / "old.py"
    )
    _charter(tree, extra=misc)
    assert not [
        x for x in _lines(setup, tree) if "-> agent_ops.carved" in x or "residual" in x
    ]
    twin = child.replace('"agent_ops.carved"', '"agent_ops.twin"')
    _charter(tree, extra=misc + child + twin)
    assert _mods(setup, tree) == plain


def test_split_grants_cover_a_new_module_its_edges_and_an_empty_test_module(
    setup: Setup, tree: Path
) -> None:
    base = (
        '[[module]]\nname = "tests"\npaths = ["tests/**"]\n'
        '[[module]]\nname = "agent_ops.misc"\npaths = ["src/misc/**"]\nbudget_lines = 50\n'
        'consumers = ["agent_ops.hook"]\n'
    )
    (setup.repo / "src" / "misc").mkdir()
    _ = (setup.repo / "src" / "misc" / "old.py").write_text("x = 1\n", "utf-8")
    _charter(setup.repo, extra=base)
    new = "agent_ops.fit"
    scopes = [
        f"new-module:agent_ops.misc->{new}",
        "new-module:tests->tests.fit",
        f"edge:{new}->agent_ops.tools",
    ]
    assert _grant(setup, scopes[2], _pair(setup.repo, scopes[2])) == 1
    for scope in scopes:
        assert _grant(setup, scope, _pair(setup.repo, scope)) == 0
    tree = shutil.copytree(setup.repo, tree.parent / "tree3")
    (tree / "src" / "misc" / "fit").mkdir()
    _ = (tree / "src" / "misc" / "fit" / "a.py").write_text("y = 1\n", "utf-8")
    _ = (tree / "src" / "misc" / "old.py").write_text("x = 2\n", "utf-8")
    fit = (
        f'[[module]]\nname = "{new}"\npaths = ["src/misc/fit/**"]\nbudget_lines = 30\n'
        'external = []\nconsumers = ["agent_ops.misc"]\n'
        '[[module]]\nname = "tests.fit"\npaths = []\ntests = ["tests/fit/**"]\n'
        "budget_lines = 40\nexternal = []\nconsumers = []\n"
    )
    cache = setup.repo / "src" / "misc" / "__pycache__"
    cache.mkdir()
    _ = (cache / "old.cpython-314.pyc").write_bytes(b"pyc")
    _charter(tree, consumers=f'"{new}"', extra=fit + base)
    assert _mods(setup, tree) == [
        "limit-weakening:module.agent_ops.misc.split=practice",
        "limit-weakening:module.agent_ops.tools.consumers=practice",
        "limit-weakening:module.tests.fit.paths=practice",
        "limit-weakening:module.tests.split=practice",
    ]
    _charter(
        tree,
        consumers=f'"{new}"',
        extra=fit.replace("paths = []", 'paths = ["x"]') + base,
    )
    assert "limit-weakening:module.tests.split=practice" not in _mods(setup, tree)


def test_digest_grant_requires_expert_review_and_charter_imports_only(
    setup: Setup, tree: Path
) -> None:
    scope = "limit-weakening:317b4d03e13c"
    check = "limit-weakening charter-existing-imports=true"
    assert _grant(setup, scope, _pair(setup.repo, scope)) == 1
    assert _rows() == []
    assert _grant(setup, scope, _pair(setup.repo, scope, expert_note=check)) == 0
    expected = [f"{scope}=practice"]
    assert _lines(setup) == expected
    _charter(tree, imports='"agent_ops.tools"', consumers='"agent_ops.parser"')
    cfg = tree / "agent-practice-sprawl.toml"
    _ = cfg.write_text(
        cfg.read_text("utf-8").replace(
            'consumers = ["agent_ops.parser"]',
            'consumers = ["agent_ops.parser"]\npublic = ["src/tools.py"]',
        ),
        "utf-8",
    )
    assert _lines(setup, tree) == expected
    _charter(tree, budget=120, imports='"agent_ops.tools"')
    assert _lines(setup, tree) == []
    _charter(tree, extra="[guardrails]\nmax_accepted = 25\n")
    assert _lines(setup, tree) == []
    _charter(tree, extra="[guardrails]\nmax_expiry_days = 120\n")
    assert _lines(setup, tree) == []
    _charter(tree, imports='"agent_ops.tools"')
    (d := tree / ".agent-practice-sprawl").mkdir()
    _ = (d / "baseline.json").write_text(
        json.dumps({"sections": {"edges": {"a -> b : x": {"accepted": "2026-12-20"}}}}),
        "utf-8",
    )
    assert _lines(setup, tree) == []


def test_inert_digest_grant_says_why_at_grant_and_check_time(
    setup: Setup,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scope = "limit-weakening:317b4d03e13c"
    check = "limit-weakening charter-existing-imports=true"
    shutil.rmtree(setup.repo / ".git")
    git = ["git", "-C", str(setup.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
        _ = subprocess.run([*git, *args], check=True)
    worktree = tmp_path / "worker"
    _ = subprocess.run([*git, "worktree", "add", "-q", str(worktree)], check=True)
    _charter(worktree, budget=120)
    monkeypatch.chdir(worktree)
    assert _grant(setup, scope, _pair(setup.repo, scope, expert_note=check)) == 0
    out = capsys.readouterr().out
    reason = "also changes agent_ops.parser.budget_lines"
    assert "WARNING" in out
    assert reason in out
    assert f"exports {scope}" not in out

    def passed(_root: Path, _env: dict[str, str]) -> int:
        return 0

    monkeypatch.setattr(sprawl_grant, "run_strict_check", passed)
    assert cli.main(["decisions", "sprawl-check"]) == 0
    assert reason in capsys.readouterr().out


@pytest.mark.parametrize(
    "case",
    [
        ("decision", "", EDGE, "has severity decision, needs info"),
        ("info", "elsewhere", EDGE, "names repo elsewhere, needs"),
        ("info", "", "unrelated", f"lacks the line {EDGE}"),
    ],
)
def test_grant_refusal_names_the_mismatch(
    setup: Setup,
    case: tuple[briefs.Severity, str, str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    severity, repo_name, line, reason = case
    decision, _ = setup.briefs[EDGE]
    opinion = briefs.BriefInput(
        "practice", "Other opinion", line, severity, repo=repo_name or str(setup.repo)
    )
    assert _grant(setup, EDGE, (decision, briefs.add_brief(opinion).id)) == 1
    err = capsys.readouterr().err
    assert "expert opinion" in err
    assert reason in err


def test_edge_lines_name_only_graph_source_files(setup: Setup) -> None:
    more = setup.repo / "src" / "more"
    (more / "__pycache__").mkdir()
    _ = (more / "__pycache__" / "extra.cpython-314.pyc").write_bytes(b"\0")
    _ = (more / "__pycache__" / "stale.py").write_text("x = 1\n", encoding="utf-8")
    _ = (more / "api.ts").write_text("x\n", encoding="utf-8")
    (more / "pkg.py").mkdir()
    _ = (more / "notes.txt").write_text("n\n", encoding="utf-8")
    _ = (more / "view.tsx").write_text("x\n", encoding="utf-8")
    _ = (more / "made.py").write_text("x = 1\n", encoding="utf-8")
    _ = (more / "lib.py").write_text("x = 1\n", encoding="utf-8")
    text = (setup.repo / "agent-practice-sprawl.toml").read_text(encoding="utf-8")
    growth = (
        '[growth]\ngenerated = ["src/more/made.py"]\nvendor = ["src/more/lib.py"]\n'
    )
    _ = (setup.repo / "agent-practice-sprawl.toml").write_text(
        growth + text.replace('"src/more/*.py"', '"src/more/**"'), encoding="utf-8"
    )
    assert _grant(setup, EDGE) == 0
    edges = [line for line in _lines(setup) if line.startswith(EDGE_LINE)]
    assert edges == [
        f"{EDGE_LINE}src/more/api.ts=practice",
        f"{EDGE_LINE}src/more/extra.py=practice",
        f"{EDGE_LINE}src/more/view.tsx=practice",
        f"{EDGE_LINE}src/tools.py=practice",
    ]


def test_edge_lines_keep_a_literal_deleted_in_the_tree(
    setup: Setup, tree: Path
) -> None:
    _ = (setup.repo / "src" / "tools.py").write_text("x = 1\n", encoding="utf-8")
    assert _grant(setup, EDGE) == 0
    assert f"{EDGE_LINE}src/tools.py=practice" in _lines(setup, tree)


def test_globs_contained_refuses_a_parent_step_after_a_newline() -> None:
    parent = {"paths": ["src/**"]}
    assert not sprawl_repo.globs_contained(parent, {"paths": ["src/a\nb/../../x"]})
    assert sprawl_repo.globs_contained(parent, {"paths": ["src/a/x.py"]})
