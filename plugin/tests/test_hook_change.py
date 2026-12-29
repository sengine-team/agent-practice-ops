"""The reviewed hook change route, against real git repositories."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path

import pytest
from _hook_change_helpers import (
    AUTHOR,
    GIT,
    PROFILE,
    REVIEWER,
    Repo,
    allow_list,
    file_briefs,
    grant,
    herdr_with_caller_in,
    make_repo,
    settings,
    task_for,
)
from agent_ops import (
    dispatch_worker,
    dispatch_worktree_store,
    divisions,
    herdr_launch,
    hook_change,
    hook_change_cli,
    hook_change_judge,
    hook_change_review,
    merge_hold_gate,
    pipeline_git,
)
from agent_ops import (
    hook_change_files as files,
)
from agent_ops.hook_change import HookChangeError


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    return make_repo(tmp_path, monkeypatch)


def test_granted_change_passes_once_and_stays_used_after_a_reset(repo: Repo) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    assert "no grant" in repo.merge_refusal(change)
    grant(repo, change)
    assert repo.merge_refusal(change) == ""
    assert repo.merge_refusal(change, use=True) == ""
    # Never landed, or landed and moved back: the target is where it was.
    assert "used up" in repo.merge_refusal(change)
    with pytest.raises(HookChangeError, match="used up"):
        grant(repo, change)
    _ = repo.git("merge", "-q", "--ff-only", change.tip)
    assert repo.merge_refusal(change) == ""  # nothing left to merge


def test_merge_gate_refuses_and_no_lead_can_release_it(repo: Repo) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    diff = ("refs/heads/master", "refs/heads/work")
    held = merge_hold_gate.refusal(
        [AUTHOR], str(repo.path), diff, GIT, state_dir=repo.state
    )
    assert held is not None
    assert (held.id, held.authority) == ("hook-change", "owner")
    grant(repo, change)
    assert (
        merge_hold_gate.refusal(
            [AUTHOR], str(repo.path), diff, GIT, state_dir=repo.state
        )
        is None
    )


def test_unit_merges_and_new_commits_have_no_grant(repo: Repo) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    grant(repo, change)
    other = hook_change_judge.Change(change.repo, "r-run", change.base, change.tip)
    assert "no grant" in repo.merge_refusal(other)
    _ = repo.git("checkout", "-q", "work")
    newer = repo.commit({"src/test.py": "x = 1\n"})
    _ = repo.git("checkout", "-q", "master")
    moved = hook_change_judge.Change(change.repo, AUTHOR, change.base, newer)
    assert "no grant" in repo.merge_refusal(moved)


def test_unlisted_repo_is_untouched_but_cannot_be_granted(repo: Repo) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    repo.allow()
    assert repo.merge_refusal(change) == ""
    with pytest.raises(HookChangeError, match="not listed"):
        _ = hook_change.check_scope(GIT, str(repo.path), "master")


def test_bad_config_and_missing_records_refuse(repo: Repo) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    grant(repo, change)
    (repo.state / "dispatches" / f"{REVIEWER}.json").unlink()
    assert "refused" in repo.merge_refusal(change)
    path = allow_list()
    _ = path.write_text("repos = [", encoding="utf-8")
    assert "cannot be read as TOML" in repo.merge_refusal(change)


def test_standalone_repo_and_user_wide_hooks_refuse(repo: Repo) -> None:
    stranger = repo.path.parent / "stranger"
    stranger.mkdir()
    _ = subprocess.run(["git", "init", "-qb", "master", str(stranger)], check=True)
    repo.allow(stranger, repo.path)
    with pytest.raises(HookChangeError, match="no division"):
        _ = hook_change.check_scope(GIT, str(stranger), "master")
    home = Path.home() / ".claude"
    home.mkdir(parents=True)
    (home / "settings.json").symlink_to(repo.path / files.CLAUDE)
    with pytest.raises(HookChangeError, match="user-wide"):
        _ = hook_change.check_scope(GIT, str(repo.path), "master")


@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"reviewer": AUTHOR}, "review dispatch"),
        ({"reviewer": ""}, "not a dispatch"),
        ({"decided_by": REVIEWER}, "author or the expert"),
        ({"verdict": "reject"}, "rejected"),
    ],
)
def test_review_must_be_independent(
    repo: Repo, kwargs: dict[str, str], why: str
) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    repo.launch(REVIEWER, "review", "p-review", task_for(change))
    weakens = hook_change_judge.judge(GIT, change, change.base)
    pair = file_briefs(repo, change, weakens, **kwargs)
    with pytest.raises(HookChangeError, match=why):
        _ = hook_change_review.check_review(
            change, "practice", pair, weakens=weakens, state=repo.state
        )


def test_expert_in_the_author_or_lead_pane_refuses(repo: Repo) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    grant(repo, change, lead="p-review")
    assert "expert is the lead" in repo.merge_refusal(change)
    repo.launch(REVIEWER, "review", "p-author", task_for(change))
    assert "expert is the author" in repo.merge_refusal(change)


def test_old_briefs_expire(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    grant(repo, change)
    later = time.time() + 25 * 60 * 60
    monkeypatch.setattr(time, "time", lambda: later)
    assert "24 hours" in repo.merge_refusal(change)


def test_weakenings_are_named_in_both_briefs(repo: Repo) -> None:
    weaker = PROFILE.replace('"enforce"', '"observe"').replace("true", "false")
    change = repo.branch({files.PROFILE: weaker})
    repo.launch(REVIEWER, "review", "p-review", task_for(change))
    weakens = hook_change_judge.judge(GIT, change, change.base)
    assert weakens == [
        "hook-change-weakens: mode goes from enforce to observe",
        "hook-change-weakens: outside_venv is turned off",
    ]
    pair = file_briefs(repo, change, [])
    with pytest.raises(HookChangeError, match="lacks the line hook-change-weakens"):
        _ = hook_change_review.check_review(
            change, "practice", pair, weakens=weakens, state=repo.state
        )


@pytest.mark.parametrize(
    "changes",
    [
        {files.CLAUDE: settings(files.CLAUDE, {"env": {"A": "1"}})},
        {files.CLAUDE: settings(files.CLAUDE, {"permissions": {"allow": ["Bash"]}})},
        {files.CLAUDE: settings(files.CLAUDE).replace('"timeout": 10', '"timeout": 1')},
        {
            files.CLAUDE: settings(files.CLAUDE).replace(
                '"failClosed": true', '"failClosed": 1'
            )
        },
        {files.CLAUDE: settings(files.CLAUDE).replace("apply_patch", "Nothing")},
        {files.CLAUDE: '{"hooks": {}, ' + settings(files.CLAUDE)[1:]},
        {files.CODEX: "{}"},
        {files.CHECKER: "def (\n"},
        {"agent_verify/__init__.py": "x = 1\n"},
        {files.CHECKER: "MODE = 2\n", "sub/.claude/settings.json": "{}"},
        {"src/only.py": "x = 1\n"},
    ],
)
def test_changes_beyond_the_hooks_are_refused(
    repo: Repo, changes: dict[str, str]
) -> None:
    change = repo.branch(changes)
    with pytest.raises(HookChangeError):
        _ = hook_change_judge.judge(GIT, change, change.base)


def test_an_older_verify_group_may_become_the_required_one(repo: Repo) -> None:
    old = json.loads(settings(files.CLAUDE))
    del old["hooks"]["PreToolUse"][0]["hooks"][0]["onFailure"]
    _ = repo.commit({files.CLAUDE: json.dumps(old)})
    change = repo.branch({files.CLAUDE: settings(files.CLAUDE)})
    assert hook_change_judge.judge(GIT, change, change.base) == []


def test_only_the_division_lead_may_grant(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    repo.launch(REVIEWER, "review", "p-review", task_for(change))
    records = {AUTHOR: (str(repo.path), str(repo.path), "work", files.GRANTABLE)}
    monkeypatch.setattr(hook_change_cli, "_record", records.__getitem__)
    pair = file_briefs(repo, change, hook_change_judge.judge(GIT, change, change.base))
    target = f"{AUTHOR}@{change.base}..{change.tip}"
    agents = {"name": "", "label": ""}
    herdr = herdr_with_caller_in("p-lead")
    monkeypatch.setattr(divisions, "live_agents", lambda _h: [])
    monkeypatch.setattr(divisions, "pane_agent_name", lambda *_a: agents["name"])
    monkeypatch.setattr(divisions, "live_workspace_label", lambda *_a: agents["label"])
    monkeypatch.setenv("HERDR_PANE_ID", "p-lead")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w1")
    with pytest.raises(HookChangeError, match="division lead"):
        _ = hook_change_cli.grant(target, pair, herdr)  # an independent session
    lead = divisions.load_divisions()["practice"]
    agents["name"] = divisions.agent_name(lead)
    agents["label"] = divisions.leader_workspace_labels(lead)[0]
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", REVIEWER)
    with pytest.raises(HookChangeError, match="worker sessions"):
        _ = hook_change_cli.grant(target, pair, herdr)
    monkeypatch.delenv("AGENT_OPS_DISPATCH_ID")
    assert hook_change_cli.grant(target, pair, herdr).startswith("granted")
    assert repo.merge_refusal(change) == ""


def test_stage_commits_the_scratch_bytes_and_finishes_after_a_crash(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = repo.git("checkout", "-qb", "work")
    records = {AUTHOR: (str(repo.path), str(repo.path), "work", files.GRANTABLE)}
    monkeypatch.setattr(hook_change_cli, "_record", records.__getitem__)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", AUTHOR)
    scratch = tmp_path / "checker.py"
    _ = scratch.write_bytes(b"MODE = 2\r\n")
    # What a stage that stopped before moving the branch leaves behind.
    _ = (repo.path / files.CHECKER).write_bytes(scratch.read_bytes())
    said = hook_change_cli.stage({files.CHECKER: str(scratch)}, "update", repo.path)
    tip = repo.git("rev-parse", "HEAD")
    assert said.startswith(f"staged {tip}")
    assert repo.git("status", "--porcelain") == ""
    assert (repo.path / files.CHECKER).read_bytes() == b"MODE = 2\r\n"
    with pytest.raises(HookChangeError, match="outside the repo"):
        _ = hook_change_cli.stage(
            {files.CHECKER: str(repo.path / files.CHECKER)}, "again", repo.path
        )


def test_landing_needs_a_grant_and_uses_it_before_the_merge(repo: Repo) -> None:
    change = repo.branch({files.CHECKER: "MODE = 2\n"})
    _ = repo.git("branch", "release", "master")
    _ = repo.git("checkout", "-q", "release")
    tree = repo.path.parent / "wt"
    _ = repo.git("worktree", "add", "-q", str(tree), "work")
    rec = dispatch_worktree_store.DispatchWorktree(
        AUTHOR, "practice", str(repo.path), str(tree), "work", change.base, "ao", 1.0
    )
    dispatch_worktree_store.upsert_record(rec, repo.state)
    opts = pipeline_git.LandOptions(change.tip, "release", state_dir=repo.state)
    refused = pipeline_git.fast_forward_land(rec, opts)
    assert (refused.ok, "no grant" in refused.detail) == (False, True)
    grant(repo, change)
    # A merge that fails after the grant was marked leaves nothing to reuse.
    (repo.path / ".git" / "index.lock").touch()
    assert not pipeline_git.fast_forward_land(rec, opts).ok
    (repo.path / ".git" / "index.lock").unlink()
    again = pipeline_git.fast_forward_land(rec, opts)
    assert "used up" in again.detail


def test_dispatch_flag_adds_exactly_the_grantable_files() -> None:
    args = argparse.Namespace(mode="build", write_path=["src/"], hook_change=True)
    opts = dispatch_worker.options_from_args(args, lambda *_a: herdr_launch.PermSpec())
    assert opts.write_paths == ("src/", *files.GRANTABLE)
