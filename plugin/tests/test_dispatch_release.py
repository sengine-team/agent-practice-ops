"""Tests for ``agent-ops dispatch --mode release`` grants, env, brief and CLI flags."""

from __future__ import annotations

import argparse
import json
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _worktree_merge_helpers import _git, _herdr_stub, _init_repo, _setup_env
from agent_ops import (
    dispatch_cli,
    dispatch_release,
    dispatch_worker,
    dispatch_worktree,
    herdr_launch,
    oversee,
)
from agent_ops import release_auth as rg
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner


def _agy_herdr(
    workspaces: list[dict[str, str]], calls: list[list[str]] | None = None
) -> Runner:
    base = _herdr_stub(workspaces, calls)

    def run(args: Sequence[str]) -> CommandResult:
        if tuple(args[:2]) == ("agent", "read"):
            if calls is not None:
                calls.append(list(args))
            return CommandResult(0, "───\n> \n───\n", "")
        if tuple(args[:2]) == ("agent", "get"):
            if calls is not None:
                calls.append(list(args))
            body = json.dumps({"result": {"agent": {"agent_status": "working"}}})
            return CommandResult(0, body, "")
        return base(args)

    return run


def _release_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-rel"
    _init_repo(repo, branch="master")
    _ = _git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    return repo


def test_dispatch_release_pins_commit_in_env_and_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _release_repo(tmp_path, monkeypatch)
    head = _git(repo, "rev-parse", "HEAD")
    calls: list[list[str]] = []
    flags = dispatch_release.ReleaseFlags(
        (f"v0.1.5@{head[:8]}",), (("origin", "refs/tags/v0.1.5"),)
    )
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Release v0.1.5", mode="release", release=flags
    )
    res = dispatch_worker.dispatch_worker(opts, runner=_agy_herdr([], calls))
    assert res.error == ""
    ws = next(c for c in calls if c[:2] == ["workspace", "create"])
    assert ws[ws.index("--cwd") + 1] == str(repo)
    assert "AGENT_OPS_MODE=release" in ws
    auth = next(a for a in ws if a.startswith(f"{rg.RELEASE_AUTH_ENV}="))
    grants = rg.grants_from_env(dict([auth.split("=", 1)]))
    assert (grants.tags, grants.pushes) == (
        (rg.TagGrant("v0.1.5", head),),
        (rg.PushGrant("origin", "refs/tags/v0.1.5"),),
    )
    assert dispatch_worktree.load_worktrees(tmp_path / "st" / "agent-ops") == []
    prompt = next(c for c in calls if c[:2] == ["agent", "prompt"])
    body = Path(prompt[3].removeprefix("Read ").removesuffix(" and follow it."))
    text = body.read_text("utf-8")
    assert f"git tag -a v0.1.5 {head} -m v0.1.5" in text
    assert "git push origin refs/tags/v0.1.5" in text
    assert "release-and-deploy" in text


@pytest.mark.parametrize(
    ("tags", "pushes", "expect"),
    [
        ((), (), "at least one"),
        (("v0.1.5",), (), "<name>@<commit>"),
        (("v0.1.5@deadbeef",), (), "not found"),
        (("bad..name@HEAD",), (), "invalid tag name"),
        ((), (("nowhere", "refs/tags/v1"),), "not configured"),
        ((), (("origin", "+refs/tags/v1"),), "invalid push ref"),
        ((), (("origin", "master:master"),), "invalid push ref"),
    ],
)
def test_resolve_grants_rejects_bad_scopes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tags: tuple[str, ...],
    pushes: tuple[tuple[str, str], ...],
    expect: str,
) -> None:
    repo = _release_repo(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match=re.escape(expect)):
        _ = dispatch_release.resolve_grants(repo, tags, pushes)


def test_grant_flags_need_release_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _release_repo(tmp_path, monkeypatch)
    flags = dispatch_release.ReleaseFlags(("v1@HEAD",))
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Build", release=flags, scope="existing-module-fix"
    )
    with pytest.raises(ValueError, match="need --mode release"):
        _ = dispatch_worker.dispatch_worker(opts, runner=_herdr_stub([]))


@pytest.mark.parametrize("dry_run", [False, True])
def test_local_release_cannot_hold_a_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    repo = _release_repo(tmp_path, monkeypatch)
    opts = dispatch_worker.DispatchOptions(
        str(repo),
        "Release",
        mode="release",
        machine="local",
        dry_run=dry_run,
        release=dispatch_release.ReleaseFlags(("v1@HEAD",)),
        hold_reason="review",
    )
    result = dispatch_worker.dispatch_worker(opts, runner=_herdr_stub([]))
    assert result.error == "--hold requires a dispatch worktree"


def test_cli_parses_release_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = argparse.ArgumentParser()
    dispatch_cli.configure_dispatch_parser(parser, ("claude",))
    raw = 'agent-knowledge "Release v0.1.5" --mode release --allow-tag v0.1.5@abc1234'
    args = parser.parse_args(shlex.split(f"{raw} --allow-push origin refs/tags/v0.1.5"))
    seen: list[dispatch_worker.DispatchOptions] = []
    monkeypatch.setattr(
        dispatch_cli, "cmd_dispatch", lambda o, _link, **_kw: (seen.append(o), 0)[1]
    )
    perm = herdr_launch.as_perm_spec(herdr_launch.DEFAULT_PERMISSIONS)
    assert oversee.cmd_dispatch_args(args, lambda *_a: perm) == 0
    assert seen[0].mode == "release"
    assert seen[0].release == dispatch_release.ReleaseFlags(
        ("v0.1.5@abc1234",), (("origin", "refs/tags/v0.1.5"),)
    )


def test_release_requires_exact_latest_full_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    from agent_ops.commands import make_runner
    from agent_ops.verification_batch import tracked_batch
    from agent_ops.verification_release import require_full

    repo = _release_repo(tmp_path, monkeypatch)
    old = _git(repo, "rev-parse", "HEAD")
    (repo / "agent-ops-verification.toml").write_text("version=1\nenabled=true\n")
    _ = _git(repo, "add", ".")
    _ = _git(repo, "commit", "-m", "policy")
    head = _git(repo, "rev-parse", "HEAD")
    batch = tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    for rev, host in ((old, socket.gethostname()), (head, "other-host")):
        batch.record(
            "full-result", commit=rev, host=host, profile="ci", passed=True, exit_code=0
        )
    with pytest.raises(ValueError, match="Missing full"):
        _ = require_full(repo, head)
    batch.record(
        "full-result",
        commit=head,
        host=socket.gethostname(),
        profile="ci",
        passed=True,
        exit_code=0,
    )
    assert require_full(repo, head)
    batch.record("full-started", commit=head, host=socket.gethostname(), profile="ci")
    with pytest.raises(ValueError, match="incomplete"):
        _ = require_full(repo, head)
