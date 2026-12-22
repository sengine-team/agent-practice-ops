"""Codex preflight persists approvals for the registered checkout it will launch."""

from __future__ import annotations

import json
import shlex
from contextlib import nullcontext
from typing import TYPE_CHECKING

import pytest
from agent_ops import offload, offload_local
from agent_ops.codex_hook_gate import check_launch_hooks
from agent_ops.commands import CommandResult, make_runner
from agent_ops.divisions import config_path
from agent_ops.jsontypes import JsonObject
from test_codex_hook_trust import FakeServer

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

COMMAND = (
    r"""bash -c 'cd "$(git rev-parse --show-toplevel)" && python3 -c """
    r""""import subprocess,sys; src=subprocess.check_output([\"git\",\"show\","""
    r"""\"master:agent_verify/check.py\"]); exec(compile(src,\"master:agent_verify/check.py\","""
    r"""\"exec\"), {\"__name__\":\"__main__\"})"'"""
)


def _worktree(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "project"
    repo.mkdir()
    checkout = tmp_path / "worker"
    git = make_runner("git", cwd=repo)
    assert git(["init", "-qb", "master"]).returncode == 0
    assert git(["config", "core.hooksPath", "/dev/null"]).returncode == 0
    path = repo / ".codex/hooks.json"
    path.parent.mkdir()
    data = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": COMMAND}]}]}}
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    _ = (repo / "agent-verify.toml").write_text('base = "master"\n', encoding="utf-8")
    (repo / "agent_verify").mkdir()
    _ = (repo / "agent_verify/check.py").write_text("pass\n", encoding="utf-8")
    assert git(["add", "."]).returncode == 0
    assert (
        git(
            [
                "-c",
                "user.name=Agent Ops",
                "-c",
                "user.email=agent@example.invalid",
                "commit",
                "-qm",
                "approved baseline",
            ]
        ).returncode
        == 0
    )
    assert git(["worktree", "add", "-qb", "worker", str(checkout)]).returncode == 0
    return repo, checkout


@pytest.mark.parametrize(
    "case", ["baseline", "primary", "edited", "unregistered", "symlink", "metadata"]
)
def test_project_gate_approves_only_committed_registered_hooks(
    tmp_path: Path,
    case: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    repo, checkout = _worktree(tmp_path)
    if case != "unregistered":
        config = config_path()
        config.parent.mkdir(parents=True, exist_ok=True)
        _ = config.write_text(
            f'[divisions.demo]\nrepos = ["{repo}"]\n', encoding="utf-8"
        )
    path = (repo if case == "primary" else checkout) / ".codex/hooks.json"
    if case == "edited":
        _ = path.write_text(
            path.read_text(encoding="utf-8").replace("Stop", "SessionStart"),
            encoding="utf-8",
        )
    if case == "metadata":
        (checkout / ".git").chmod(0o666)
    if case == "symlink":
        path.unlink()
        path.symlink_to(repo / ".codex/hooks.json")
    key = f"{path}:stop:0:0"
    hook = JsonObject(
        key=key,
        command=COMMAND,
        source="project",
        sourcePath=str(path),
        enabled=True,
        currentHash="sha256:one",
        trustStatus="untrusted",
    )
    server = FakeServer([hook])
    check = check_launch_hooks(checkout, lambda: nullcontext(server), tmp_path)
    if case in {"baseline", "primary"}:
        assert check.ok
        assert check.retrusted == (key,)
        assert check_launch_hooks(checkout, lambda: nullcontext(server), tmp_path).ok
        assert len(server.writes) == 1
    else:
        assert check.untrusted == (key,)
        assert check.refused
        assert not server.writes


def test_remote_codex_hook_preflight_uses_the_host_and_quotes_the_folder(
    tmp_path: Path,
) -> None:
    host = offload.OffloadHost("desk", "desk-ssh")
    cwd = tmp_path / "worker's folder"
    calls: list[list[str]] = []

    def ssh(argv: Sequence[str]) -> CommandResult:
        calls.append(list(argv))
        return CommandResult(1, "Codex hooks need review: project key")

    error = offload_local.remote_codex_hook_error(host, cwd, ssh=ssh)
    assert "desk" in error
    assert "project key" in error
    assert calls[0][-2] == "desk-ssh"
    assert shlex.split(calls[0][-1]) == [
        "agent-ops",
        "trust-codex-hooks",
        "--launch-dir",
        str(cwd),
    ]
    assert len(calls) == 1


@pytest.mark.parametrize("legacy_error", ["", "Could not trust Codex hooks"])
def test_remote_codex_hook_preflight_retries_older_agent_ops(
    tmp_path: Path, legacy_error: str
) -> None:
    calls: list[list[str]] = []
    cwd = tmp_path / "worker's folder"

    def ssh(argv: Sequence[str]) -> CommandResult:
        calls.append(list(argv))
        if len(calls) == 1:
            return CommandResult(
                2,
                stderr=f"usage: agent-ops ...\nagent-ops: error: unrecognized arguments: --launch-dir {cwd}\n",
            )
        return CommandResult(int(bool(legacy_error)), stdout=legacy_error)

    host = offload.OffloadHost("desk", "desk-ssh")
    error = offload_local.remote_codex_hook_error(host, cwd, ssh=ssh)
    assert error == (
        f"Codex hook preflight failed on desk: {legacy_error}" if legacy_error else ""
    )
    assert calls[0][:-1] == calls[1][:-1]
    assert calls[1][-1] == "agent-ops trust-codex-hooks"
    assert len(calls) == 2
