"""Test merge gates, hold commands and live configuration checks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, git, git_runner, init_repo
from _prebrief_helpers import receipt_verifier
from agent_ops import (
    briefs,
    cli,
    dispatch_worker,
    dispatch_worktree,
    dispatch_worktree_churn,
    merge_hold_gate,
    merge_holds,
    standing_desk,
)
from agent_ops.commands import CommandResult
from agent_ops.dispatch_worktree_store import DispatchWorktree

if TYPE_CHECKING:
    from collections.abc import Sequence


@pytest.fixture(autouse=True)
def _config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))


def _herdr(_args: object) -> CommandResult:
    return CommandResult(0, '{"result": {"agents": []}}', "")


def _dispatch(tmp_path: Path, files: dict[str, str], gate: str = "gate: pass") -> str:
    """A finished build dispatch with ``files`` committed and a gate brief filed."""
    repo = init_repo(tmp_path)
    rec = dispatch_worktree.prepare_build_worktree(repo, "d-held", "ap", "ao-held")
    assert rec is not None
    tree = Path(rec.worktree)
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (tree / name).write_text(text)
    _ = git(tree, "add", "-A")
    _ = git(tree, "commit", "-m", "work")
    tip = git(tree, "rev-parse", "HEAD")
    report = briefs.BriefInput(
        "ap", "Done", f"{gate}\ncommit: {tip}", "info", "repo", rec.dispatch_id
    )
    _ = briefs.add_brief(report)
    return rec.dispatch_id


def _tick() -> dispatch_worktree.IntegrateResult:
    return dispatch_worktree.integrate_completed(herdr=_herdr)[0]


def _release(hold_id: str) -> None:
    assert not isinstance(merge_holds.release_hold(hold_id, {}), str)


def test_brief_hold_lines_parse_reasons() -> None:
    text = "gate: pass. hold: owner-review\nHold: wait for screenshots; hold: none"
    assert merge_hold_gate.brief_hold_reasons(text) == [
        "owner-review",
        "wait for screenshots",
    ]
    assert merge_hold_gate.brief_hold_reasons("gate: pass, threshold: 3") == []


def test_brief_hold_refuses_merge_until_owner_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    did = _dispatch(tmp_path, {"app.txt": "new\n"}, "gate: pass\nhold: owner-review")
    held = _tick()
    assert (held.outcome, held.brief_id[:3]) == ("pending", "mh-")
    assert "owner-review" in held.detail
    [hold] = merge_holds.load_holds()
    assert (hold.key, hold.authority, hold.released) == (did, "owner", None)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    refused = merge_holds.release_hold(hold.id, os.environ)
    assert "plain terminal" in str(refused)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert cli.main(["hold", "release", hold.id, "--note", "seen"]) == 0
    [done] = merge_holds.load_holds()
    assert (done.released_by, done.release_note) == ("owner", "seen")
    assert _tick().outcome == "merged"


def test_cli_hold_by_branch_and_lead_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    did = _dispatch(tmp_path, {"app.txt": "new\n"})
    argv = [
        "hold",
        "add",
        f"dispatch/{did}",
        "--reason",
        "rebase",
        "--authority",
        "lead",
    ]
    assert cli.main(argv) == 0
    assert _tick().outcome == "pending"
    [hold] = merge_holds.load_holds()
    assert cli.main(["hold", "list"]) == 0
    assert (
        f"{hold.id}  dispatch/{did}  rebase  [lead releases; open]"
        in capsys.readouterr().out
    )
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-other")
    assert cli.main(["hold", "release", hold.id]) == 1
    assert "worker sessions" in capsys.readouterr().err
    monkeypatch.delenv("AGENT_OPS_DISPATCH_ID")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "lead-1")
    assert cli.main(["hold", "release", hold.id]) == 0
    assert merge_holds.load_holds()[0].released_by == "session lead-1"
    assert cli.main(["hold", "release", hold.id]) == 1
    assert _tick().outcome == "merged"


def test_live_config_symlink_holds_merge_until_released(tmp_path: Path) -> None:
    did = _dispatch(tmp_path, {"plugin/Bar.qml": "Item {}\n"})
    link = Path(os.environ["XDG_CONFIG_HOME"], "omarchy", "plugins", "bar")
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "repo" / "plugin", target_is_directory=True)
    (tmp_path / "repo" / "plugin").mkdir()
    held = _tick()
    assert held.outcome == "pending"
    [hold] = merge_holds.load_holds()
    assert (hold.key, hold.reason, hold.authority) == (did, "live-config", "owner")
    assert hold.detail == f"plugin/Bar.qml live through {link}"
    _release(hold.id)
    assert _tick().outcome == "merged"


def test_portfolio_repos_symlink_does_not_hold_merge(tmp_path: Path) -> None:
    _ = _dispatch(tmp_path, {"app.txt": "new\n"})
    link = Path(
        os.environ["XDG_CONFIG_HOME"],
        "agent-practice-sprawl",
        "portfolio-repos",
        "repo",
    )
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "repo", target_is_directory=True)
    assert _tick().outcome == "merged"
    assert merge_holds.load_holds() == []


def test_runtime_symlink_still_holds_when_portfolio_repos_present(
    tmp_path: Path,
) -> None:
    did = _dispatch(tmp_path, {"plugin/Bar.qml": "Item {}\n"})
    portfolio = Path(
        os.environ["XDG_CONFIG_HOME"],
        "agent-practice-sprawl",
        "portfolio-repos",
        "repo",
    )
    portfolio.parent.mkdir(parents=True)
    portfolio.symlink_to(tmp_path / "repo", target_is_directory=True)
    link = Path(os.environ["XDG_CONFIG_HOME"], "omarchy", "plugins", "bar")
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "repo" / "plugin", target_is_directory=True)
    (tmp_path / "repo" / "plugin").mkdir()
    held = _tick()
    assert held.outcome == "pending"
    [hold] = merge_holds.load_holds()
    assert (hold.key, hold.reason, hold.authority) == (did, "live-config", "owner")
    assert hold.detail == f"plugin/Bar.qml live through {link}"
    _release(hold.id)
    assert _tick().outcome == "merged"


@pytest.mark.parametrize("authority", ["lead", "owner"])
def test_standing_codex_desk_retains_identity_for_hold_release(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    authority: merge_holds.Authority,
) -> None:
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w-practice")
    monkeypatch.setenv("CODEX_THREAD_ID", "codex-lead")
    monkeypatch.setattr(
        standing_desk, "_lookup_workspace_label", lambda _: "practice:ovr"
    )
    hold = merge_holds.add_hold(merge_holds.new_hold("d-test", "review", authority))
    code = cli.main(["hold", "release", hold.id])
    [saved] = merge_holds.load_holds()
    if authority == "owner":
        assert code == 1
        assert "CODEX_THREAD_ID" in capsys.readouterr().err
        assert saved == hold
    else:
        assert code == 0
        assert saved.released_by == "session codex-lead"


def test_release_records_lead_desk_without_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "cfg/agent-ops/config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text('[divisions.agent-practice]\nshort = "practice"\n')
    monkeypatch.setenv("AGENT_RUNS_MODE", "route")
    monkeypatch.setenv("AGENT_OPS_DIVISION", "agent-practice")
    hold = merge_holds.add_hold(merge_holds.new_hold("d-test", "review", "lead"))
    assert cli.main(["hold", "release", hold.id]) == 0
    assert cli.main(["hold", "list", "--all"]) == 0
    assert "released by lead practice:ovr" in capsys.readouterr().out
    assert merge_holds.load_holds()[0].released_by == "lead practice:ovr"


@pytest.mark.parametrize(
    ("mode", "corrupt"), [("build", False), ("build", True), ("review", False)]
)
def test_dispatch_hold_exists_before_worker_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, corrupt: bool
) -> None:
    repo = init_repo(tmp_path)
    if corrupt:
        store = merge_holds.store_path()
        store.parent.mkdir(parents=True, exist_ok=True)
        _ = store.write_text("{not json")
    calls: list[list[str]] = []
    launch = fake_herdr(calls)

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args[:2]) == ["agent", "start"]:
            [hold] = merge_holds.load_holds()
            [worktree] = dispatch_worktree.load_worktrees()
            assert (hold.reason, hold.authority, hold.released) == (
                "review",
                "lead",
                None,
            )
            assert hold.key == worktree.dispatch_id
        return launch(args)

    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: herdr)
    rc = cli.main(
        [
            "dispatch",
            str(repo),
            "Fix it",
            "--machine=local",
            "--kind=agy",
            "--hold=review",
            f"--mode={mode}",
            *(["--scope=existing-module-fix"] if mode == "build" else []),
        ]
    )
    refused = corrupt or mode == "review"
    assert rc == int(refused)
    assert any(c[:2] == ["agent", "start"] for c in calls) is not refused


def test_merge_ignores_paths_no_live_symlink_exposes(tmp_path: Path) -> None:
    _ = _dispatch(tmp_path, {"docs/x.md": "x\n"})
    link = Path(os.environ["XDG_CONFIG_HOME"], "plugin")
    link.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "repo" / "plugin").mkdir()
    link.symlink_to(tmp_path / "repo" / "plugin")
    assert _tick().outcome == "merged"
    assert merge_holds.load_holds() == []


def test_unreadable_hold_store_refuses_every_merge(tmp_path: Path) -> None:
    _ = _dispatch(tmp_path, {"app.txt": "new\n"})
    store = merge_holds.store_path()
    store.parent.mkdir(parents=True, exist_ok=True)
    _ = store.write_text("{not json")
    held = _tick()
    assert (held.outcome, held.brief_id) == ("pending", "store")
    assert "unreadable" in held.detail
    assert cli.main(["hold", "list"]) == 1
    store.unlink()
    assert _tick().outcome == "merged"


@pytest.mark.parametrize(
    ("place", "repo_rel"),
    [
        (".config/omarchy/plugins/bar", "plugin/Bar.qml"),
        (".config/systemd/user/app.service", "systemd/app.service"),
        (".local/bin/my-tool", "bin/my-tool"),
        (".claude/skills/my-skill", "skills/my-skill"),
        (".agents/skills/my-skill", "skills/my-skill"),
    ],
)
def test_widened_live_symlink_roots_hold_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str, repo_rel: str
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    did = _dispatch(tmp_path, {repo_rel: "updated\n"})
    target = tmp_path / "repo" / repo_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    link = home / place
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    loop = home / ".local/bin/loop"
    loop.parent.mkdir(parents=True, exist_ok=True)
    loop.symlink_to(loop)
    held = _tick()
    assert held.outcome == "pending"
    [hold] = merge_holds.load_holds()
    assert (hold.key, hold.reason, hold.authority) == (did, "live-config", "owner")
    assert hold.detail == f"{repo_rel} live through {link}"
    _release(hold.id)
    assert _tick().outcome == "merged"


def test_symlinked_root_and_enforce_hold_composition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, real_skills = tmp_path / "home", tmp_path / "real-skills"
    real_skills.mkdir(parents=True)
    (home / ".config/systemd").mkdir(parents=True)
    (home / ".config/systemd/user").symlink_to(real_skills)
    monkeypatch.setenv("HOME", str(home))
    cfg = tmp_path / "cfg/agent-ops/config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    _ = cfg.write_text('[receipts]\nmode = "enforce"\n', encoding="utf-8")
    verifier = receipt_verifier(tmp_path, monkeypatch)
    _ = verifier(0, "")
    did = _dispatch(tmp_path, {"skills/s.md": "v2\n"}, "gate: pass\nhold: owner-review")
    (tmp_path / "repo/skills").mkdir(parents=True, exist_ok=True)
    (real_skills / "s").symlink_to(tmp_path / "repo/skills")
    assert "owner-review" in _tick().detail
    _release(merge_holds.load_holds()[0].id)
    assert "live-config" in _tick().detail
    _release(merge_holds.load_holds()[1].id)
    _ = verifier(1, "echo missing: s")
    refused = _tick()
    assert (refused.outcome, refused.detail) == (
        "pending",
        "receipt-missing: missing: s",
    )
    assert len(merge_holds.load_holds()) == 2
    bad = merge_hold_gate.refusal(
        (did,),
        str(tmp_path / "repo"),
        ("a", "b"),
        lambda _args: CommandResult(1, "", "bad base"),
    )
    assert bad is not None
    assert bad.describe() == "receipt-missing: bad base"


def test_add_is_idempotent_and_release_unknown_refused() -> None:
    first = merge_holds.add_hold(merge_holds.new_hold("k", "owner-review", "owner"))
    again = merge_holds.add_hold(merge_holds.new_hold("k", "owner-review", "owner"))
    assert again == first
    assert merge_holds.release_hold("mh-missing", {}) == "No merge hold mh-missing."


def test_held_candidate_skips_remote_push_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import dispatch_merge_candidate

    ident = _dispatch(tmp_path, {"new.txt": "content"})
    _ = merge_holds.add_hold(merge_holds.new_hold(ident, "local only", "lead"))

    def no_probe(*_args: object, **_kwargs: object) -> None:
        pytest.fail("held dispatch tried to check origin")

    monkeypatch.setattr(dispatch_merge_candidate, "push_hold_detail", no_probe)
    assert _tick().outcome == "pending"


def _outside_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in merge_holds.OWNER_ONLY_ENVS:
        monkeypatch.delenv(key, raising=False)


def test_hold_add_without_authority_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["hold", "add", "d-1", "--reason", "rebase"]) == 2
    assert "--authority owner or --authority lead" in capsys.readouterr().err
    assert merge_holds.load_holds() == []


def test_owner_corrects_a_tier_and_the_original_record_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _outside_sessions(monkeypatch)
    old = merge_holds.add_hold(merge_holds.new_hold("d-1", "rebase", "owner"))
    argv = ["hold", "retier", old.id, "--authority", "lead", "--reason", "mistake"]
    assert cli.main(argv) == 0
    before, after = merge_holds.load_holds()
    assert (before.id, before.authority, before.created) == (
        old.id,
        "owner",
        old.created,
    )
    assert before.released is not None
    assert before.released_by == "owner"
    assert before.release_note == f"tier corrected to lead as {after.id}: mistake"
    assert (after.key, after.reason, after.authority, after.released) == (
        "d-1",
        "rebase",
        "lead",
        None,
    )


@pytest.mark.parametrize("env", merge_holds.OWNER_ONLY_ENVS)
def test_a_marked_agent_shell_cannot_lower_an_owner_hold(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], env: str
) -> None:
    _outside_sessions(monkeypatch)
    old = merge_holds.add_hold(merge_holds.new_hold("d-1", "rebase", "owner"))
    monkeypatch.setenv(env, "x")
    argv = ["hold", "retier", old.id, "--authority", "lead", "--reason", "mistake"]
    assert cli.main(argv) == 1
    assert "needs the owner" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        _ = cli.main([*argv, "--owner-said", "lower it"])
    assert merge_holds.load_holds() == [old]


@pytest.mark.parametrize(
    ("authority", "reason", "want"),
    [("owner", "typo", "already owner"), ("lead", "  ", "needs a reason")],
)
def test_retier_refuses_no_change_and_a_blank_reason(
    *,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    authority: str,
    reason: str,
    want: str,
) -> None:
    _outside_sessions(monkeypatch)
    old = merge_holds.add_hold(merge_holds.new_hold("d-1", "rebase", "owner"))
    argv = ["hold", "retier", old.id, "--authority", authority, "--reason", reason]
    assert cli.main(argv) == 1
    assert want in capsys.readouterr().err
    assert merge_holds.load_holds() == [old]


def _retier(ident: str, tier: str) -> int:
    return cli.main(
        ["hold", "retier", ident, "--authority", tier, "--reason", "mistake"]
    )


def test_an_owner_pipeline_hold_blocks_and_is_never_auto_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _outside_sessions(monkeypatch)
    reason = "pipeline:repo:review"
    merge_hold_gate.pipeline_hold("d-1", reason)
    [lead] = merge_holds.load_holds()
    repo = init_repo(tmp_path)
    base = git(repo, "rev-parse", "HEAD")
    _ = (repo / "README.md").write_text("updated\n")
    _ = git(repo, "commit", "-am", "Update README")
    scope = (("d-1",), str(repo), (base, git(repo, "rev-parse", "HEAD")), reason)

    assert merge_hold_gate.refusal_for(scope, git_runner) is None
    assert _retier(lead.id, "owner") == 0
    owner = merge_holds.load_holds()[-1]
    assert merge_hold_gate.refusal_for(scope, git_runner) == owner

    merge_hold_gate.pipeline_hold("d-1", reason, release=True)

    assert merge_holds.load_holds()[-1] == owner


def test_an_automatic_release_is_not_recorded_as_the_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _outside_sessions(monkeypatch)
    merge_hold_gate.pipeline_hold("d-1", "pipeline:repo:review")
    merge_hold_gate.pipeline_hold("d-1", "pipeline:repo:review", release=True)
    [hold] = merge_holds.load_holds()
    assert hold.released_by == "agent-ops"


@pytest.mark.parametrize(
    "marker",
    [
        "CLAUDECODE",
        "CODEX_SANDBOX",
        "GROK_SESSION_ID",
        "GROK_CLI",
        "ANTIGRAVITY_AGENT",
        "ANTIGRAVITY_CONVERSATION_ID",
    ],
)
def test_a_harness_marker_is_not_the_owner(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], marker: str
) -> None:
    _outside_sessions(monkeypatch)
    old = merge_holds.add_hold(merge_holds.new_hold("d-1", "rebase", "owner"))
    monkeypatch.setenv(marker, "1")
    assert cli.main(["hold", "release", old.id]) == 1
    assert _retier(old.id, "lead") == 1
    assert capsys.readouterr().err.count("needs the owner") == 2
    assert merge_holds.load_holds() == [old]


def test_adding_again_after_a_correction_returns_the_open_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _outside_sessions(monkeypatch)
    old = merge_holds.add_hold(merge_holds.new_hold("d-1", "rebase", "owner"))
    assert _retier(old.id, "lead") == 0
    fixed = merge_holds.load_holds()[-1]

    again = merge_holds.add_hold(merge_holds.new_hold("d-1", "rebase", "lead"))

    assert again == fixed
    assert cli.main(["hold", "release", fixed.id]) == 0
    refiled = merge_holds.add_hold(merge_holds.new_hold("d-1", "rebase", "lead"))
    assert refiled.released is not None
    assert len(merge_holds.load_holds()) == 2


def test_a_retiered_churn_hold_is_still_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _outside_sessions(monkeypatch)
    old = merge_holds.add_hold(
        merge_holds.new_hold("d-1", "path-churn", "lead", source="path-churn")
    )
    assert _retier(old.id, "owner") == 0
    fixed = merge_holds.load_holds()[-1]
    record = DispatchWorktree("d-1", "ap", "r", "w", "b", "base", "worker", 1.0)

    def unlisted(_args: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "no diff")

    held = dispatch_worktree_churn.churn_refusal(record, "m", "o", unlisted, None)

    assert held is not None
    assert held.brief_id == fixed.id
