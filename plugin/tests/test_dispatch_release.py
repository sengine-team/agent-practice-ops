"""Tests for ``agent-ops dispatch --mode release`` grants, env, brief and CLI flags."""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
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


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _release_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / "cfg" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)
    toml = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = (cfg / "config.toml").write_text(toml, encoding="utf-8")
    repo = tmp_path / "agent-practice-rel"
    repo.mkdir()
    for raw in (
        "init -b master",
        "config user.name T",
        "config user.email t@e",
        "commit --allow-empty -m initial",
    ):
        _ = _git(repo, *raw.split())
    _ = _git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    return repo


def _herdr_stub(calls: list[list[str]]):
    root = {"result": {"root_pane": {"workspace_id": "w1", "pane_id": "w1:p1"}}}
    replies = {
        ("agent", "list"): json.dumps({"result": {"agents": []}}),
        ("workspace", "list"): json.dumps({"result": {"workspaces": []}}),
        ("workspace", "create"): json.dumps(root),
    }

    def run(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        return CommandResult(0, replies.get((args[0], args[1]), "{}"), "")

    return run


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
    res = dispatch_worker.dispatch_worker(opts, runner=_herdr_stub(calls))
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
    monkeypatch.setattr(dispatch_cli, "cmd_dispatch", lambda o: (seen.append(o), 0)[1])
    perm = herdr_launch.as_perm_spec(herdr_launch.DEFAULT_PERMISSIONS)
    assert oversee.cmd_dispatch_args(args, lambda *_a: perm) == 0
    assert seen[0].mode == "release"
    assert seen[0].release == dispatch_release.ReleaseFlags(
        ("v0.1.5@abc1234",), (("origin", "refs/tags/v0.1.5"),)
    )
