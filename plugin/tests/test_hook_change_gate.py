"""One test for each rule of the reviewed hook change route."""

from __future__ import annotations

import json
import os
import pwd
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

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
from _worktree_merge_helpers import _file_result, _git, _herdr_stub
from agent_ops import (
    briefs,
    cli,
    dispatch_worktree,
    dispatch_worktree_store,
    divisions,
    hook_change,
    hook_change_cli,
    hook_change_judge,
    hook_change_review,
    merge_holds,
)
from agent_ops import (
    hook_change_files as files,
)
from agent_ops.hook_change import HookChangeError

if TYPE_CHECKING:
    from agent_ops.hook_change_judge import Change

NEW = {files.CHECKER: "MODE = 2\n"}
OTHER = "d-20260101-0000-cccc"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    return make_repo(tmp_path, monkeypatch)


def reviewed(repo: Repo, changes: dict[str, str] | None = None) -> Change:
    change = repo.branch(changes or NEW)
    repo.launch(REVIEWER, "review", "p-review", task_for(change))
    return change


def check(repo: Repo, change: Change, pair: tuple[str, str]) -> None:
    _ = hook_change_review.check_review(
        change, "practice", pair, weakens=repo.judge(change), state=repo.state
    )


def records(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = {AUTHOR: (str(repo.path), str(repo.path), "work", files.GRANTABLE)}
    monkeypatch.setattr(hook_change_cli, "_record", rows.__getitem__)


# Who filed the expert brief, and what the reviewer was launched for.


def test_an_expert_brief_filed_by_hand_is_refused(repo: Repo) -> None:
    change = reviewed(repo)
    pair = file_briefs(repo, change, repo.judge(change), filed_by="")
    with pytest.raises(HookChangeError, match="not filed by the review dispatch"):
        check(repo, change, pair)


def test_an_expert_brief_that_was_refiled_is_refused(repo: Repo) -> None:
    change = reviewed(repo)
    pair = file_briefs(repo, change, repo.judge(change))
    path = repo.state / "briefs" / "practice.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    for row in rows:
        if row["id"] == pair[1]:
            row["entries"] = ["an earlier summary"]
    _ = path.write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(HookChangeError, match="refiled"):
        check(repo, change, pair)


def test_the_review_dispatch_must_be_launched_for_this_tip(repo: Repo) -> None:
    change = reviewed(repo)
    repo.launch(REVIEWER, "review", "p-review", "hook-change-review:" + "0" * 40)
    pair = file_briefs(repo, change, repo.judge(change))
    with pytest.raises(HookChangeError, match="not launched to review"):
        check(repo, change, pair)


def test_the_review_command_files_a_brief_that_counts(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = reviewed(repo)
    records(repo, monkeypatch)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", REVIEWER)
    herdr = herdr_with_caller_in("p-review")
    said = hook_change_cli.review(AUTHOR, "approve", herdr)
    (expert,) = [b for b in briefs.list_briefs() if b.id in said]
    assert (expert.filed_by, expert.run_id) == (REVIEWER, REVIEWER)
    decision, _ = file_briefs(repo, change, repo.judge(change), reviewer="")
    check(repo, change, (decision, expert.id))


@pytest.mark.parametrize(
    ("dispatch", "pane", "why"),
    [
        ("", "p-review", "not a dispatch"),
        (AUTHOR, "p-author", "review dispatch"),
        (REVIEWER, "p-elsewhere", "not running in the pane"),
    ],
)
def test_only_the_review_dispatch_in_its_pane_may_file(
    repo: Repo, *, monkeypatch: pytest.MonkeyPatch, dispatch: str, pane: str, why: str
) -> None:
    _ = reviewed(repo)
    records(repo, monkeypatch)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", dispatch)
    with pytest.raises(HookChangeError, match=why):
        _ = hook_change_cli.review(AUTHOR, "approve", herdr_with_caller_in(pane))
    assert briefs.list_briefs() == []


def test_the_review_command_refuses_another_tip(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = reviewed(repo)
    repo.launch(REVIEWER, "review", "p-review", "Review something else")
    records(repo, monkeypatch)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", REVIEWER)
    with pytest.raises(HookChangeError, match="not launched to review"):
        _ = hook_change_cli.review(AUTHOR, "approve", herdr_with_caller_in("p-review"))


def test_a_review_rejection_is_filed(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = reviewed(repo)
    records(repo, monkeypatch)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", REVIEWER)
    _ = hook_change_cli.review(AUTHOR, "reject", herdr_with_caller_in("p-review"))
    pair = file_briefs(repo, change, repo.judge(change))
    with pytest.raises(HookChangeError, match="rejected"):
        check(repo, change, pair)


# One repository, however it is spelled, and a list only the account controls.


def test_another_spelling_of_a_listed_repo_is_gated(repo: Repo) -> None:
    change = reviewed(repo)
    other = repo.path.parent / "spelling"
    other.symlink_to(repo.path)
    respelled = hook_change_judge.Change(str(other), AUTHOR, change.base, change.tip)
    assert "hook change refused" in repo.merge_refusal(respelled)


def test_a_linked_worktree_of_a_listed_repo_is_gated(repo: Repo) -> None:
    change = reviewed(repo)
    tree = repo.path.parent / "linked"
    _ = repo.git("worktree", "add", "-q", "--detach", str(tree))
    linked = hook_change_judge.Change(str(tree), AUTHOR, change.base, change.tip)
    assert "hook change refused" in repo.merge_refusal(linked)


@pytest.mark.parametrize("variable", ["XDG_CONFIG_HOME", "HOME"])
def test_the_environment_cannot_move_the_list(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    change = reviewed(repo)
    monkeypatch.setenv(variable, str(repo.path.parent / "elsewhere"))
    assert "hook change refused" in repo.merge_refusal(change)


@pytest.mark.parametrize(
    "text",
    ["repos = [", 'repos = "x"', "repos = [1]", 'repos = ["/nonexistent/repo"]'],
)
def test_a_list_that_cannot_be_read_stops_only_hook_merges(
    repo: Repo, text: str
) -> None:
    plain = repo.branch({"src/app.py": "x = 1\n"})
    _ = allow_list().write_text(text, encoding="utf-8")
    assert repo.merge_refusal(plain) == ""
    for changes in (NEW, {".claude/settings.local.json": "{}"}):
        refused = repo.merge_refusal(repo.branch(changes))
        assert "no hook file may merge until" in refused


def test_a_repo_that_protects_more_than_the_grantable_files_cannot_be_listed(
    repo: Repo,
) -> None:
    wider = PROFILE.replace('"agent_verify/", ', '"agent_verify/", "justfile", ')
    tip = repo.commit({files.PROFILE: wider})
    with pytest.raises(HookChangeError, match=r"cannot be listed.*justfile"):
        _ = hook_change.check_scope(GIT, str(repo.path), tip)
    change = repo.branch({"justfile": "check:\n"})
    assert "cannot be listed" in repo.merge_refusal(change)


def test_the_user_wide_check_uses_the_accounts_home(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = SimpleNamespace(pw_dir=str(repo.path))
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: home)
    allow_list().parent.mkdir(parents=True)
    repo.allow(repo.path)
    with pytest.raises(HookChangeError, match="user-wide"):
        _ = hook_change.check_scope(GIT, str(repo.path), "master")


# Files no grant covers.


@pytest.mark.parametrize(
    "path",
    [
        ".claude/settings.local.json",
        ".claude/hooks/guard.sh",
        ".grok/hooks/guard.json",
        ".codex/config.toml",
        "sub/.codex/hooks.json",
        "sub/.claude/settings.json",
        ".Claude/settings.json",
        "Agent_Verify/check.py",
        ".CLAUDE/Settings.Local.JSON",
    ],
)
def test_a_hook_file_no_grant_covers_is_refused(repo: Repo, path: str) -> None:
    change = repo.branch({path: "{}"})
    assert f"no grant covers {path}" in repo.merge_refusal(change)


@pytest.mark.parametrize("name", [".claude", ".codex", ".grok", "agent_verify"])
@pytest.mark.parametrize("kind", ["symlink", "gitlink"])
def test_a_bare_hook_folder_entry_is_refused(repo: Repo, name: str, kind: str) -> None:
    _ = repo.git("checkout", "-qB", "work", "master")
    _ = repo.git("rm", "-rqf", "--ignore-unmatch", "--", name)
    if kind == "symlink":
        (repo.path / name).symlink_to("elsewhere")
        _ = repo.git("add", "--", name)
    else:
        head = repo.git("rev-parse", "HEAD")
        _ = repo.git("update-index", "--add", "--cacheinfo", f"160000,{head},{name}")
    _ = repo.git("commit", "-qm", "entry")
    tip = repo.git("rev-parse", "HEAD")
    _ = repo.git("checkout", "-qf", "master")
    change = hook_change_judge.Change(str(repo.path), AUTHOR, tip + "^", tip)
    refused = repo.merge_refusal(change)
    assert "no grant covers" in refused
    assert name in refused


def test_an_uncovered_file_is_refused_before_any_checker_exists(repo: Repo) -> None:
    _ = repo.git("rm", "-q", files.CHECKER)
    _ = repo.git("commit", "-qm", "no checker yet")
    change = repo.branch({".claude/settings.local.json": "{}"})
    assert "no grant covers" in repo.merge_refusal(change)


def test_a_path_that_is_no_repository_is_refused(repo: Repo) -> None:
    change = reviewed(repo)
    gone = str(repo.path.parent / "gone")
    moved = hook_change_judge.Change(gone, AUTHOR, change.base, change.tip)
    assert "is not a repository" in repo.merge_refusal(moved)


@pytest.mark.parametrize("verdict", ["approve", "reject"])
def test_the_review_command_parses(verdict: str) -> None:
    line = ["hook-change", "review", AUTHOR, f"--{verdict}"]
    assert cli._parser().parse_args(line).verdict == verdict


def test_a_list_of_the_wrong_shape_is_named(repo: Repo) -> None:
    change = repo.branch(NEW)
    _ = allow_list().write_text('repos = "x"', encoding="utf-8")
    assert "must be a list of paths" in repo.merge_refusal(change)


def test_a_protected_path_no_grant_covers_is_refused(repo: Repo) -> None:
    change = repo.branch({"agent_verify/helper.py": "x = 1\n"})
    assert "cannot be listed" not in repo.merge_refusal(change)
    assert "no grant" in repo.merge_refusal(change) or "not grantable" in (
        repo.merge_refusal(change)
    )
    with pytest.raises(HookChangeError, match="not grantable: agent_verify/helper"):
        _ = repo.judge(change)


def test_an_unknown_key_in_the_list_is_named(repo: Repo) -> None:
    change = repo.branch(NEW)
    _ = allow_list().write_text(f'repo = ["{repo.path}"]\n', encoding="utf-8")
    refused = repo.merge_refusal(change)
    assert f"{allow_list()}: unknown key repo" in refused


def fake_herdr(path: Path, pane: str, shell: int, seen: Path) -> None:
    """A herdr program that records its environment and places ``pane``."""
    info = {"pane_id": pane, "shell_pid": shell}
    reply = json.dumps({"result": {"process_info": info}})
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(
        f"#!/bin/sh\n/usr/bin/env > '{seen}'\nprintf '%s\\n' '{reply}'\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def as_reviewer(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Run ``hook-change review`` as a command would, claiming the review dispatch."""
    _ = reviewed(repo)
    records(repo, monkeypatch)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", REVIEWER)
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/elsewhere/herdr.sock")
    monkeypatch.setenv("HERDR_SESSION", "elsewhere")
    return ["hook-change", "review", AUTHOR, "--approve"]


def test_a_herdr_on_path_is_not_asked_who_the_caller_is(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = as_reviewer(repo, monkeypatch)
    asked, theirs = tmp_path / "asked", tmp_path / "theirs"
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    fake_herdr(home / ".local/bin/herdr", "p-review", 2**30, asked)
    fake_herdr(tmp_path / "front" / "herdr", "p-review", os.getppid(), theirs)
    monkeypatch.setenv("PATH", f"{tmp_path / 'front'}:{os.environ['PATH']}")
    assert hook_change_cli.cmd_args(cli._parser().parse_args(line)) == 1
    assert not theirs.exists()
    assert briefs.list_briefs() == []
    names = {
        row.partition("=")[0] for row in asked.read_text(encoding="utf-8").splitlines()
    }
    assert not {n for n in names if n.startswith(("HERDR_", "XDG_"))}
    assert f"HOME={home}" in asked.read_text(encoding="utf-8").splitlines()


def test_without_the_installed_herdr_no_one_is_identified(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    line = as_reviewer(repo, monkeypatch)
    assert hook_change_cli.cmd_args(cli._parser().parse_args(line)) == 1
    assert "herdr is not installed at" in capsys.readouterr().out


# Content rules.


def broken_settings(edit: str) -> str:
    document = json.loads(settings(files.CLAUDE))
    hooks = document["hooks"]
    if edit == "twice":
        hooks["Stop"] *= 2
    elif edit == "absent":
        hooks["Stop"] = []
    elif edit == "no event":
        del hooks["Stop"]
    elif edit == "event not a list":
        hooks["PostToolUse"] = {}
    elif edit == "hooks not an object":
        document["hooks"] = []
    return json.dumps(document)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (broken_settings("twice"), "exactly once"),
        (broken_settings("absent"), "exactly once"),
        (broken_settings("no event"), "exactly once"),
        (broken_settings("event not a list"), "is not a list"),
        (broken_settings("hooks not an object"), "not an object"),
        ("{", "not valid JSON"),
        ("[]", "not a JSON object"),
        ('{"a": 1, ' + settings(files.CLAUDE)[1:-1] + ', "a": 1}', "repeats a key"),
    ],
)
def test_each_settings_rule(repo: Repo, text: str, why: str) -> None:
    change = repo.branch({files.CLAUDE: text})
    with pytest.raises(HookChangeError, match=why):
        _ = repo.judge(change)


def test_a_group_with_another_command_is_not_an_agent_verify_group(repo: Repo) -> None:
    document = json.loads(settings(files.CLAUDE))
    mine = document["hooks"]["Stop"][0]["hooks"][0]
    mixed = {"hooks": [mine, {"type": "command", "command": "other"}]}
    document["hooks"]["Stop"].append(mixed)
    _ = repo.commit({files.CLAUDE: json.dumps(document)})
    change = repo.branch({files.CLAUDE: settings(files.CLAUDE)})
    with pytest.raises(HookChangeError, match="more than the agent-verify hooks"):
        _ = repo.judge(change)


@pytest.mark.parametrize(
    ("old", "new", "line"),
    [
        ('"enforce"', '"observe"', "mode goes from enforce to observe"),
        ("outside_venv = true", "outside_venv = false", "outside_venv is turned off"),
        ('"agent-verify.toml", ', "", "hook path agent-verify.toml is no longer"),
        ('"typecheck"', '"true"', "the check recipe changes to true"),
        ('["src/"]', "[]", "src/ is no longer type checked"),
        ("= 60", "= 1", "the check timeout changes to 1"),
    ],
)
def test_each_weakening_is_named(repo: Repo, old: str, new: str, line: str) -> None:
    change = repo.branch({files.PROFILE: PROFILE.replace(old, new)})
    (found,) = repo.judge(change)
    assert line in found


def test_a_checker_change_is_named_as_a_possible_weakening(repo: Repo) -> None:
    (found,) = repo.judge(repo.branch(NEW))
    assert "checker code changes" in found


@pytest.mark.parametrize(
    ("profile", "why"),
    [
        (PROFILE.replace('"master"', '"other"'), "may not change its base branch"),
        (PROFILE + "[", "not valid TOML"),
    ],
)
def test_each_profile_rule(repo: Repo, profile: str, why: str) -> None:
    change = repo.branch({files.PROFILE: profile})
    with pytest.raises(HookChangeError, match=why):
        _ = repo.judge(change)


def test_the_profile_must_name_a_usable_branch(repo: Repo) -> None:
    profile = PROFILE.replace('"master"', '"a b"')
    _ = repo.commit({files.PROFILE: profile})
    change = repo.branch(NEW)
    with pytest.raises(HookChangeError, match="no usable base branch"):
        _ = repo.judge(change)


def test_the_profile_must_exist(repo: Repo) -> None:
    _ = repo.git("rm", "-q", files.PROFILE)
    _ = repo.git("commit", "-qm", "no profile")
    with pytest.raises(HookChangeError, match="is missing"):
        _ = repo.judge(repo.branch(NEW))


@pytest.mark.parametrize("kind", ["symlink", "executable"])
def test_a_hook_file_must_stay_a_plain_file(repo: Repo, kind: str) -> None:
    _ = repo.git("checkout", "-qB", "work", "master")
    path = repo.path / files.CHECKER
    if kind == "symlink":
        path.unlink()
        path.symlink_to("elsewhere")
    else:
        path.chmod(0o755)
    _ = repo.git("commit", "-qam", kind)
    tip = repo.git("rev-parse", "HEAD")
    _ = repo.git("checkout", "-q", "master")
    change = hook_change_judge.change_for(
        GIT, (AUTHOR, str(repo.path)), ("master", tip)
    )
    with pytest.raises(HookChangeError, match="regular, non-executable"):
        _ = repo.judge(change)


def test_a_file_that_moved_on_the_target_is_refused(repo: Repo) -> None:
    change = repo.branch(NEW)
    _ = repo.commit({files.CHECKER: "MODE = 3\n"})
    with pytest.raises(HookChangeError, match="moved on the target"):
        _ = hook_change_judge.judge(GIT, change, "master")


def test_a_repo_without_a_checker_needs_no_grant(repo: Repo) -> None:
    _ = repo.git("rm", "-q", files.CHECKER)
    _ = repo.git("commit", "-qm", "no checker yet")
    assert repo.merge_refusal(repo.branch(NEW)) == ""


# Briefs and launch records.


@pytest.mark.parametrize(
    ("field", "value", "why"),
    [
        ("dispatch_id", "d-20260101-0000-ffff", "recorded review dispatch"),
        ("repo", "/other", "recorded review dispatch"),
        ("mode", "build", "recorded review dispatch"),
        ("pane", "", "recorded review dispatch"),
    ],
)
def test_each_launch_record_rule(repo: Repo, field: str, value: str, why: str) -> None:
    change = reviewed(repo)
    pair = file_briefs(repo, change, repo.judge(change))
    path = repo.state / "dispatches" / f"{REVIEWER}.json"
    row = json.loads(path.read_text(encoding="utf-8"))
    _ = path.write_text(json.dumps({**row, field: value}), encoding="utf-8")
    with pytest.raises(HookChangeError, match=why):
        check(repo, change, pair)


@pytest.mark.parametrize(
    ("index", "field", "value", "why"),
    [
        (0, "severity", "info", "must be a decision brief"),
        (1, "severity", "decision", "must be a info brief"),
        (1, "repo", "/other", "must be a info brief"),
        (0, "division", "other", "is not from division"),
        (0, "summary", "nothing", "lacks the line hook-change:"),
    ],
)
def test_each_brief_rule(
    repo: Repo, *, index: int, field: str, value: str, why: str
) -> None:
    change = reviewed(repo)
    pair = file_briefs(repo, change, repo.judge(change))
    path = repo.state / "briefs" / "practice.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    for row in rows:
        if row["id"] == pair[index]:
            row[field] = value
    _ = path.write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(HookChangeError, match=why):
        check(repo, change, pair)


def test_a_named_brief_must_exist(repo: Repo) -> None:
    change = reviewed(repo)
    with pytest.raises(HookChangeError, match="does not exist"):
        check(repo, change, ("b-none", "b-none"))


def test_the_grant_must_name_what_the_change_weakens(repo: Repo) -> None:
    change = reviewed(repo)
    grant(repo, change)
    path = repo.state / hook_change.GRANTS
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[-1]["weakens"] = []
    _ = path.write_text(json.dumps(rows), encoding="utf-8")
    assert "does not name what this change weakens" in repo.merge_refusal(change)


# Stage and grant.


def on_work(repo: Repo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    _ = repo.git("checkout", "-qb", "work")
    records(repo, monkeypatch)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", AUTHOR)
    scratch = tmp_path / "scratch.py"
    _ = scratch.write_text("MODE = 2\n", encoding="utf-8")
    return scratch


@pytest.mark.parametrize(
    ("fault", "why"),
    [
        ("folder", "from the dispatch worktree"),
        ("branch", "from the dispatch worktree"),
        ("flag", "not started with --hook-change"),
        ("launch", "recorded build dispatch"),
        ("nothing", "at least one new hook file"),
        ("edits", "other uncommitted edits"),
        ("content", "does not compile"),
    ],
)
def test_each_stage_rule(
    repo: Repo,
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
    why: str,
) -> None:
    scratch = on_work(repo, monkeypatch, tmp_path)
    cwd, chosen = repo.path, {files.CHECKER: str(scratch)}
    if fault == "folder":
        cwd = tmp_path
    elif fault == "branch":
        _ = repo.git("checkout", "-qb", "elsewhere")
    elif fault == "flag":
        rows = {AUTHOR: (str(repo.path), str(repo.path), "work", (files.CHECKER,))}
        monkeypatch.setattr(hook_change_cli, "_record", rows.__getitem__)
    elif fault == "launch":
        repo.launch(AUTHOR, "review", "p-author")
    elif fault == "nothing":
        chosen = {}
    elif fault == "edits":
        _ = (repo.path / files.CHECKER).write_text("MODE = 9\n", encoding="utf-8")
    elif fault == "content":
        _ = scratch.write_text("def (\n", encoding="utf-8")
    head = repo.git("rev-parse", "HEAD")
    with pytest.raises(HookChangeError, match=why):
        _ = hook_change_cli.stage(chosen, "update", cwd)
    assert repo.git("rev-parse", "HEAD") == head


def test_stage_needs_a_build_worktree_record(repo: Repo) -> None:
    with pytest.raises(HookChangeError, match="no build worktree"):
        _ = hook_change_cli.stage({}, "update", repo.path)


def lead(monkeypatch: pytest.MonkeyPatch, *, name: bool, label: bool) -> None:
    owner = divisions.load_divisions()["practice"]
    agent = divisions.agent_name(owner) if name else "someone"
    where = divisions.leader_workspace_labels(owner)[0] if label else "elsewhere"
    monkeypatch.setattr(divisions, "live_agents", lambda _h: [])
    monkeypatch.setattr(divisions, "pane_agent_name", lambda *_a: agent)
    monkeypatch.setattr(divisions, "live_workspace_label", lambda *_a: where)
    monkeypatch.setenv("HERDR_PANE_ID", "p-lead")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w1")
    monkeypatch.delenv("AGENT_OPS_DISPATCH_ID", raising=False)


@pytest.mark.parametrize(
    ("name", "label", "pane"),
    [
        (False, True, "p-lead"),
        (True, False, "p-lead"),
        (True, True, "p-somewhere-else"),
    ],
)
def test_each_lead_rule(
    repo: Repo, *, monkeypatch: pytest.MonkeyPatch, name: bool, label: bool, pane: str
) -> None:
    change = reviewed(repo)
    records(repo, monkeypatch)
    pair = file_briefs(repo, change, repo.judge(change))
    lead(monkeypatch, name=name, label=label)
    target = f"{AUTHOR}@{change.base}..{change.tip}"
    with pytest.raises(HookChangeError, match="only the practice division lead"):
        _ = hook_change_cli.grant(target, pair, herdr_with_caller_in(pane))


@pytest.mark.parametrize(
    ("fault", "why"),
    [
        ("format", "full IDs"),
        ("moved", "the branch is now"),
        ("pane", "the expert is the lead"),
    ],
)
def test_each_grant_rule(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, fault: str, why: str
) -> None:
    change = reviewed(repo)
    records(repo, monkeypatch)
    pair = file_briefs(repo, change, repo.judge(change))
    lead(monkeypatch, name=True, label=True)
    target = f"{AUTHOR}@{change.base}..{change.tip}"
    if fault == "format":
        target = f"{AUTHOR}@abc..def"
    elif fault == "moved":
        target = f"{AUTHOR}@{change.base}..{'0' * 40}"
    elif fault == "pane":
        monkeypatch.setenv("HERDR_PANE_ID", "p-review")
    with pytest.raises(HookChangeError, match=why):
        _ = hook_change_cli.grant(
            target, pair, herdr_with_caller_in("p-review", "p-lead")
        )
    assert not (repo.state / hook_change.GRANTS).exists()


def test_hook_change_commands_keep_the_agent_binding() -> None:
    args = cli._parser().parse_args(["hook-change", "show", AUTHOR])
    assert cli._must_keep_agent_binding(args)


# The whole route through `dispatch merge`.


def test_dispatch_merge_needs_a_grant_and_takes_it_once(repo: Repo) -> None:
    rec = dispatch_worktree.prepare_build_worktree(
        repo.path, OTHER, "practice", "ao-hook", state_dir=repo.state
    )
    assert rec is not None
    tree = Path(rec.worktree)
    _ = (tree / files.CHECKER).write_text("MODE = 2\n", encoding="utf-8")
    _ = _git(tree, "commit", "-qam", "update the checker")
    tip = _git(tree, "rev-parse", "HEAD")
    _ = _file_result(repo.path, OTHER, division="practice")
    before = repo.git("rev-parse", "master")
    herdr = _herdr_stub([])

    def merge() -> str:
        (result,) = dispatch_worktree.integrate_completed(
            herdr=herdr, state_dir=repo.state
        )
        return f"{result.outcome} {result.detail}"

    held = merge()
    assert "protected-config" in held
    ident = held.split("merge hold ")[1].split()[0]
    released = merge_holds.release_hold(ident, {}, "lead read it", state_dir=repo.state)
    assert isinstance(released, merge_holds.Hold), released
    assert "no grant" in merge()
    assert repo.git("rev-parse", "master") == before
    repo.launch(OTHER, "build", "p-author")
    change = hook_change_judge.change_for(GIT, (OTHER, str(repo.path)), ("master", tip))
    grant(repo, change)
    assert merge().startswith("merged")
    assert repo.git("show", f"master:{files.CHECKER}") == "MODE = 2"
    # Put the target and the branch back, and try the same grant again.
    _ = repo.git("reset", "-q", "--hard", before)
    _ = repo.git("branch", "-f", rec.branch, tip)
    _ = repo.git("worktree", "add", "-q", rec.worktree, rec.branch)
    dispatch_worktree_store.upsert_record(rec, repo.state)
    assert "used up" in merge()
    assert repo.git("rev-parse", "master") == before
