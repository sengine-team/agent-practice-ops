from __future__ import annotations

import itertools
import json
import os
import sys
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    decision_local,
    decision_records,
    dispatch_context,
    divisions,
    garden_prune,
    garden_scan,
    sprawl_approvals,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path


@pytest.fixture
def approvals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Callable[..., None]]:
    repo = tmp_path / "project"
    repo.mkdir()
    config = tmp_path / "config" / "agent-ops"
    config.mkdir(parents=True)
    state = tmp_path / "state" / "agent-ops"
    state.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.setenv("XDG_STATE_HOME", str(state.parent))
    delegation = briefs.add_brief(
        briefs.BriefInput("general", "Owner ruling", "Delegated Sprawl remit", "info")
    )
    plan_scope = "plan-budget:docs/plans/parser.md"
    redesign_scope = "redesign:parser"
    plan_opinion = briefs.add_brief(
        briefs.BriefInput("experts", "Plan opinion", plan_scope, "info", repo=str(repo))
    )
    redesign_opinion = briefs.add_brief(
        briefs.BriefInput(
            "experts", "Redesign opinion", redesign_scope, "info", repo=str(repo)
        )
    )
    plan_decision = briefs.add_brief(
        briefs.BriefInput(
            "public-domain", "Plan approval", plan_scope, "decision", repo=str(repo)
        )
    )
    redesign_decision = briefs.add_brief(
        briefs.BriefInput(
            "public-domain",
            "Redesign approval",
            redesign_scope,
            "decision",
            repo=str(repo),
        )
    )
    (config / "config.toml").write_text(
        f'[divisions.public-domain]\nrepos = ["{repo}"]\n'
        f'[[sprawl_delegations]]\nrepo = "{repo}"\n'
        'division = "public-domain"\n'
        'kinds = ["plan-budget", "redesign"]\n'
        f'evidence = "{delegation.id}"\n',
        encoding="utf-8",
    )

    def record(**changes: object) -> None:
        plan = {
            "repo": str(repo),
            "overseer": "public-domain",
            "kind": "plan-budget",
            "target": "docs/plans/parser.md",
            "verdict": "approve",
            "decision": plan_decision.id,
            "delegation": delegation.id,
            "expert_opinion": plan_opinion.id,
        }
        plan.update(changes)
        redesign = {
            **plan,
            "kind": "redesign",
            "target": "parser",
            "decision": redesign_decision.id,
            "expert_opinion": redesign_opinion.id,
        }
        (state / "sprawl-approvals.json").write_text(
            json.dumps([plan] if changes else [plan, redesign, redesign]),
            encoding="utf-8",
        )

    record()
    return repo, record


def test_exports_exact_grants_for_assigned_checkout(
    approvals: tuple[Path, Callable[..., None]], tmp_path: Path
) -> None:
    repo, _ = approvals
    tree = tmp_path / "worktree"
    assert dict(sprawl_approvals.env_pairs(repo, tree)) == {
        sprawl_approvals.CONTEXT_ENV: (
            "plan-budget:docs/plans/parser.md=public-domain\nredesign:parser=public-domain"
        ),
        sprawl_approvals.ROOT_ENV: str(tree),
    }
    assert not sprawl_approvals.env_pairs(tmp_path / "other", tree)


def test_grant_still_exports_after_evidence_is_archived(
    approvals: tuple[Path, Callable[..., None]],
) -> None:
    repo, _ = approvals
    for brief in briefs.list_briefs():
        _ = briefs.resolve_brief(brief.id)
    assert (
        garden_prune.run_upkeep(divisions.state_path(), now=10**10).briefs_archived == 5
    )
    assert not briefs.list_briefs(include_resolved=True)
    assert sprawl_approvals.has_grant(repo, "redesign:parser", "public-domain")
    assert (
        "redesign:parser=public-domain"
        in dict(sprawl_approvals.env_pairs(repo, repo))[
            sprawl_approvals.CONTEXT_ENV
        ].splitlines()
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"delegation": "different-ruling"},
        {"overseer": "different-division"},
        {"expert_opinion": " "},
        {"expert_opinion": "missing-expert-brief"},
        {"decision": ""},
        {"decision": "missing-decision-brief"},
        {"verdict": "retain-advisory"},
        {"kind": "production-release"},
        {"kind": "spend"},
        {"kind": "destructive-action"},
        {"kind": "external-communication"},
    ],
)
def test_unverified_and_reserved_decisions_grant_nothing(
    approvals: tuple[Path, Callable[..., None]], changes: dict[str, str]
) -> None:
    repo, record = approvals
    record(**changes)
    assert not sprawl_approvals.env_pairs(repo, repo)


@pytest.mark.parametrize("target", ["../plan.md", "/plan.md", "x\nredesign:other"])
def test_invalid_plan_path_cannot_grant_approval(
    approvals: tuple[Path, Callable[..., None]], target: str
) -> None:
    repo, record = approvals
    record(target=target)
    assert not sprawl_approvals.env_pairs(repo, repo)


def test_existing_review_for_a_different_scope_cannot_grant_approval(
    approvals: tuple[Path, Callable[..., None]],
) -> None:
    repo, record = approvals
    wrong_scope = briefs.add_brief(
        briefs.BriefInput(
            "experts", "Other scope", "redesign:parser", "info", repo=str(repo)
        )
    )
    record(expert_opinion=wrong_scope.id)
    assert not sprawl_approvals.env_pairs(repo, repo)


def test_child_environment_drops_inherited_grants_for_other_repo(
    approvals: tuple[Path, Callable[..., None]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = approvals
    monkeypatch.setenv(sprawl_approvals.CONTEXT_ENV, "redesign:parser=other")
    monkeypatch.setenv(sprawl_approvals.ROOT_ENV, str(repo))
    monkeypatch.setenv("AGENT_OPS_RELEASE_AUTH", "separate-release-context")
    env = sprawl_approvals.check_env(tmp_path / "other", tmp_path / "other")
    assert sprawl_approvals.CONTEXT_ENV not in env
    assert sprawl_approvals.ROOT_ENV not in env
    assert env["AGENT_OPS_RELEASE_AUTH"] == "separate-release-context"


@pytest.mark.parametrize("remote_cwd", ["", "/srv/offload/dispatch-1"])
def test_dispatch_passes_multiline_context_as_one_environment_value(
    approvals: tuple[Path, Callable[..., None]],
    monkeypatch: pytest.MonkeyPatch,
    remote_cwd: str,
) -> None:
    repo, _ = approvals
    calls: list[list[str]] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        if args[0:2] == ["workspace", "list"]:
            return CommandResult(0, '{"result":{"workspaces":[]}}')
        return CommandResult(
            0, '{"result":{"root_pane":{"workspace_id":"w1","pane_id":"p1"}}}'
        )

    monkeypatch.setattr(dispatch_context.pane_tmp, "allocate", lambda _key: repo)
    monkeypatch.setattr(dispatch_context.pane_tmp, "finalize", lambda *_args: None)
    ctx = dispatch_context.DispatchContext(
        repo,
        divisions.Division("public-domain"),
        "build",
        "dispatch-1",
        None,
        launch_cwd=remote_cwd,
    )
    assert dispatch_context.open_pane(herdr, ctx) == ("w1", "p1", "")
    created = next(c for c in calls if c[:2] == ["workspace", "create"])
    passed = {
        value.partition("=")[0]: value.partition("=")[2]
        for flag, value in itertools.pairwise(created)
        if flag == "--env"
    }
    assert passed[sprawl_approvals.CONTEXT_ENV].splitlines() == [
        "plan-budget:docs/plans/parser.md=public-domain",
        "redesign:parser=public-domain",
    ]
    assert passed[sprawl_approvals.ROOT_ENV] == (remote_cwd or str(repo))


def test_garden_sprawl_check_receives_only_target_repo_grants(
    approvals: tuple[Path, Callable[..., None]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = approvals
    executable = tmp_path / "agent-practice-sprawl"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"print(json.dumps([os.getenv({sprawl_approvals.CONTEXT_ENV!r}), "
        f"os.getenv({sprawl_approvals.ROOT_ENV!r}), sys.argv[1:]]))\n",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv(sprawl_approvals.CONTEXT_ENV, "redesign:parser=wrong")
    args = ["agent-practice-sprawl", "check", "--no-update"]

    expected = dict(sprawl_approvals.env_pairs(repo, repo))
    result = garden_scan.default_exec(args, repo)
    assert result.returncode == 0
    assert json.loads(result.stdout) == [
        expected[sprawl_approvals.CONTEXT_ENV],
        str(repo),
        ["check", "--no-update", "--root", str(repo)],
    ]

    other = tmp_path / "other"
    result = garden_scan.default_exec(args, other)
    assert result.returncode == 0
    assert json.loads(result.stdout) == [
        None,
        None,
        ["check", "--no-update", "--root", str(other)],
    ]


def test_standing_division_remit_preserves_exact_grant_scope(
    approvals: tuple[Path, Callable[..., None]],
) -> None:
    repo, _ = approvals
    config = divisions.config_path()
    config.write_text(
        config.read_text(encoding="utf-8").replace(f'\nrepo = "{repo}"\n', "\n"),
        encoding="utf-8",
    )
    managed = dict(sprawl_approvals.env_pairs(repo, repo))
    assert managed[sprawl_approvals.CONTEXT_ENV].splitlines() == [
        "plan-budget:docs/plans/parser.md=public-domain",
        "redesign:parser=public-domain",
    ]
    assert not sprawl_approvals.env_pairs(repo.parent / "independent", repo)


def test_one_time_remit_cannot_grant_another_target_in_the_same_repo(
    approvals: tuple[Path, Callable[..., None]],
) -> None:
    repo, _ = approvals
    config = divisions.config_path()
    config.write_text(
        config.read_text(encoding="utf-8") + 'target = "parser"\n',
        encoding="utf-8",
    )
    assert dict(sprawl_approvals.env_pairs(repo, repo))[
        sprawl_approvals.CONTEXT_ENV
    ] == ("redesign:parser=public-domain")


def test_standing_division_remit_does_not_cover_another_divisions_repo(
    approvals: tuple[Path, Callable[..., None]], tmp_path: Path
) -> None:
    repo, _ = approvals
    other = tmp_path / "finance-ledger"
    other.mkdir()
    config = divisions.config_path()
    delegation = config.read_text(encoding="utf-8").split("[[sprawl_delegations]]")[1]
    standing = delegation.replace(f'\nrepo = "{repo}"\n', "\n")
    scope = "redesign:parser"
    opinion = briefs.add_brief(
        briefs.BriefInput("experts", "Ledger opinion", scope, "info", repo=str(other))
    )
    decision = briefs.add_brief(
        briefs.BriefInput(
            "public-domain", "Ledger approval", scope, "decision", repo=str(other)
        )
    )
    (divisions.state_path() / "sprawl-approvals.json").write_text(
        json.dumps(
            [
                {
                    "repo": str(other),
                    "overseer": overseer,
                    "kind": "redesign",
                    "target": "parser",
                    "verdict": "approve",
                    "decision": decision.id,
                    "delegation": delegation.split('evidence = "')[1].split('"')[0],
                    "expert_opinion": opinion.id,
                }
                for overseer in ("public-domain", "finance")
            ]
        ),
        encoding="utf-8",
    )

    config.write_text(
        f'[divisions.public-domain]\nrepos = ["{repo}", "{other}"]\n'
        f"[[sprawl_delegations]]{standing}",
        encoding="utf-8",
    )
    assert sprawl_approvals.has_grant(other, scope, "public-domain")

    config.write_text(
        f'[divisions.public-domain]\nrepos = ["{repo}"]\n'
        f'[divisions.finance]\nrepos = ["{other}"]\n'
        f"[[sprawl_delegations]]{standing}",
        encoding="utf-8",
    )
    assert not sprawl_approvals.env_pairs(other, other)
    assert not sprawl_approvals.has_grant(other, scope, "public-domain")
    assert not sprawl_approvals.has_grant(other, scope, "finance")


@pytest.mark.parametrize(
    ("basis", "recorded"),
    [("reserved-action", False), ("binding-rule", True), (None, True)],
)
def test_local_disposition_refuses_reserved_action_basis(
    approvals: tuple[Path, Callable[..., None]], basis: str | None, recorded: bool
) -> None:
    repo, _ = approvals
    key, scope = "q-reserved", "redesign:parser"
    provenance = dict.fromkeys(decision_records.PROVENANCE_FIELDS, "Grounds")
    row = {"id": key, "kind": "question", "division": "public-domain"}
    path = decision_records.path_for_decisions()
    extra = {} if basis is None else {"provenance": provenance | {"basis": basis}}
    divisions.write_json_list(path, [row | extra])
    local = briefs.add_brief(
        briefs.BriefInput(
            "public-domain", "Disposition", f"{scope}\n{key}", "info", repo=str(repo)
        )
    )
    assert decision_local.record_local(key, local.id, scope) is recorded
    [stored] = decision_records.list_decisions()
    assert ("local_disposition" in stored) is recorded


def test_row_problem_names_digest_expert_line_and_owner_note(
    approvals: tuple[Path, Callable[..., None]],
) -> None:
    repo, _ = approvals
    target = "317b4d03e13c"
    scope = f"limit-weakening:{target}"
    delegation = briefs.add_brief(
        briefs.BriefInput("public-domain", "Delegation", scope, "info", repo=str(repo))
    )
    decision = briefs.add_brief(
        briefs.BriefInput(
            "public-domain", "Lead decision", scope, "decision", repo=str(repo)
        )
    )
    expert = briefs.add_brief(
        briefs.BriefInput("experts", "Expert opinion", scope, "info", repo=str(repo))
    )
    ev = sprawl_approvals.Evidence(
        repo=repo,
        division="public-domain",
        delegated=frozenset({("limit-weakening", delegation.id, "")}),
        briefs={b.id: b for b in (delegation, decision, expert)},
        charters={},
    )
    row = {
        "repo": str(repo),
        "overseer": "public-domain",
        "kind": "limit-weakening",
        "target": target,
        "verdict": "approve",
        "decision": decision.id,
        "delegation": delegation.id,
        "expert_opinion": expert.id,
    }
    problem = sprawl_approvals.row_problem(row, ev)
    assert "limit-weakening charter-existing-imports=true" in problem
    assert "; unreviewed digests stay with the owner" in problem
