"""Test merge gates, hold commands and live configuration checks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, git, init_repo
from _prebrief_helpers import receipt_verifier
from agent_ops import (
    briefs,
    cli,
    dispatch_worker,
    dispatch_worktree,
    merge_hold_gate,
    merge_holds,
    standing_desk,
)
from agent_ops.commands import CommandResult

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
