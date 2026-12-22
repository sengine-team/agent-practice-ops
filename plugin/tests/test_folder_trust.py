"""Tests for Claude Code and Codex workspace folder-trust pre-approval."""

from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, init_repo
from agent_ops import (
    dispatch_cli,
    dispatch_worker,
    folder_trust,
    offload,
    offload_local,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence


def test_claude_trust_fresh_existing_preserve_and_idempotent(tmp_path: Path) -> None:
    cfg = tmp_path / "nested" / ".claude.json"
    repo = tmp_path / "worktree"
    repo.mkdir()
    link = tmp_path / "repo-link"
    link.symlink_to(repo)
    resolved = str(repo.resolve())

    assert folder_trust.ensure_claude_folder_trust(link, config_path=cfg) is True
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data == {"projects": {resolved: {"hasTrustDialogAccepted": True}}}

    before = cfg.stat().st_mtime_ns
    assert folder_trust.ensure_claude_folder_trust(repo, config_path=cfg) is False
    assert cfg.stat().st_mtime_ns == before

    other = str((tmp_path / "other").resolve())
    seed = {
        "numStartups": 42,
        "theme": "dark",
        "projects": {
            other: {"hasTrustDialogAccepted": True, "lastCost": 1.25},
            resolved: {
                "allowedTools": ["Read"],
                "hasTrustDialogAccepted": False,
                "mcpServers": {"demo": {"command": "echo"}},
            },
        },
    }
    _ = cfg.write_text(json.dumps(seed, indent=2), encoding="utf-8")
    assert folder_trust.ensure_claude_folder_trust(repo, config_path=cfg) is True
    updated = json.loads(cfg.read_text(encoding="utf-8"))
    assert (updated["numStartups"], updated["theme"]) == (42, "dark")
    assert updated["projects"][other] == seed["projects"][other]
    want_proj = {
        "allowedTools": ["Read"],
        "hasTrustDialogAccepted": True,
        "mcpServers": {"demo": {"command": "echo"}},
    }
    assert updated["projects"][resolved] == want_proj


def test_claude_trust_refuses_corrupt_or_wrong_shape(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for raw in ("{not valid json", "[]", '{"projects": []}', '{"projects": {"x": 1}}'):
        cfg = tmp_path / f"bad-{abs(hash(raw))}.json"
        raw = (
            json.dumps({"projects": {str(repo.resolve()): "bad"}})
            if '"x"' in raw
            else raw
        )
        _ = cfg.write_text(raw, encoding="utf-8")
        assert folder_trust.ensure_claude_folder_trust(repo, config_path=cfg) is False
        assert cfg.read_text(encoding="utf-8") == raw


def test_codex_trust_fresh_append_update_and_idempotent(tmp_path: Path) -> None:
    cfg, repo = tmp_path / "codex" / "config.toml", tmp_path / "my repo"
    repo.mkdir()
    resolved = str(repo.resolve())
    assert folder_trust.ensure_codex_folder_trust(repo, config_path=cfg) is True
    assert (
        tomllib.loads(cfg.read_text(encoding="utf-8"))["projects"][resolved][
            "trust_level"
        ]
        == "trusted"
    )
    before = cfg.stat().st_mtime_ns
    assert folder_trust.ensure_codex_folder_trust(repo, config_path=cfg) is False
    assert cfg.stat().st_mtime_ns == before
    existing = '# Top comment\nmodel = "gpt-6.2-sol"\n\n[mcp_servers.demo]\ncommand = "demo"\n\n[projects."/other/repo"]\ntrust_level = "trusted"\n'
    _ = cfg.write_text(existing, encoding="utf-8")
    assert folder_trust.ensure_codex_folder_trust(repo, config_path=cfg) is True
    text = cfg.read_text(encoding="utf-8")
    assert "# Top comment" in text
    assert '[mcp_servers.demo]\ncommand = "demo"' in text
    parsed = tomllib.loads(text)
    assert parsed["projects"]["/other/repo"]["trust_level"] == "trusted"
    assert parsed["projects"][resolved]["trust_level"] == "trusted"


def test_codex_trust_updates_existing_section_and_refuses_corrupt(
    tmp_path: Path,
) -> None:
    repo, cfg = tmp_path / "repo", tmp_path / "config.toml"
    repo.mkdir()
    resolved = str(repo.resolve())
    untrusted = f'# Header\n[projects.\'{resolved}\']\nsandbox_mode = "workspace-write"\ntrust_level = "untrusted"  # keep note\n\n[tui]\nnotifications = true\n'
    _ = cfg.write_text(untrusted, encoding="utf-8")
    assert folder_trust.ensure_codex_folder_trust(repo, config_path=cfg) is True
    text = cfg.read_text(encoding="utf-8")
    assert ("# keep note" in text, 'sandbox_mode = "workspace-write"' in text) == (
        True,
        True,
    )
    assert "[tui]\nnotifications = true" in text
    assert tomllib.loads(text)["projects"][resolved]["trust_level"] == "trusted"
    missing_key = f'[projects."{resolved}"]\nsandbox_mode = "workspace-write"\n\n[tui]\nnotifications = false\n'
    _ = cfg.write_text(missing_key, encoding="utf-8")
    assert folder_trust.ensure_codex_folder_trust(repo, config_path=cfg) is True
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed["projects"][resolved] == {
        "sandbox_mode": "workspace-write",
        "trust_level": "trusted",
    }
    assert parsed["tui"] == {"notifications": False}
    broken = "[projects.\nnot valid toml"
    _ = cfg.write_text(broken, encoding="utf-8")
    assert folder_trust.ensure_codex_folder_trust(repo, config_path=cfg) is False
    assert cfg.read_text(encoding="utf-8") == broken


def test_config_path_resolution_defaults_and_env(tmp_path: Path) -> None:
    home = tmp_path / "user-home"
    assert folder_trust.claude_config_path({"HOME": str(home)}) == home / ".claude.json"
    assert (
        folder_trust.codex_config_path({"HOME": str(home)})
        == home / ".codex" / "config.toml"
    )
    assert (
        folder_trust.claude_config_path({"CLAUDE_CONFIG_DIR": str(tmp_path)})
        == tmp_path / ".claude.json"
    )
    assert (
        folder_trust.codex_config_path({"CODEX_HOME": str(tmp_path)})
        == tmp_path / "config.toml"
    )


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_dispatch_preapproves_worktree_before_launch_and_notes_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
) -> None:
    repo = init_repo(tmp_path)
    calls: list[list[str]] = []
    base = fake_herdr(calls)
    trusted_at_start: list[bool] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args[:2]) == ["agent", "start"]:
            wt_dir = next((repo / ".worktrees").iterdir())
            resolved = str(wt_dir.resolve())
            if kind == "claude":
                cfg = Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json"
                data = json.loads(cfg.read_text(encoding="utf-8"))
                trusted_at_start.append(
                    data["projects"][resolved]["hasTrustDialogAccepted"] is True
                )
            else:
                cfg = Path(os.environ["CODEX_HOME"]) / "config.toml"
                data = tomllib.loads(cfg.read_text(encoding="utf-8"))
                trusted_at_start.append(
                    data["projects"][resolved]["trust_level"] == "trusted"
                )
        return base(args)

    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: herdr)
    monkeypatch.setattr(
        dispatch_cli.divisions, "require_orchestrator", lambda _env: None
    )
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Update docs", "build", kind, scope="docs-only"
    )
    assert dispatch_cli.cmd_dispatch(opts) == 0
    assert trusted_at_start == [True]
    assert "(approved folder trust)" in capsys.readouterr().out

    inv = dispatch_worker.DispatchOptions(str(repo), "Inspect", "investigate", kind)
    assert dispatch_cli.cmd_dispatch(inv) == 0
    assert "(approved folder trust)" in capsys.readouterr().out
    assert dispatch_cli.cmd_dispatch(inv) == 0
    assert "(approved folder trust)" not in capsys.readouterr().out


def test_preapprove_ignores_agy_and_grok(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert folder_trust.preapprove_folder_trust("agy", repo) is False
    assert folder_trust.preapprove_folder_trust("grok", repo) is False
    assert not (Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json").exists()
    assert not (Path(os.environ["CODEX_HOME"]) / "config.toml").exists()


def test_trust_preserves_symlinks_and_handles_io_or_encoding_errors(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    resolved = str(repo.resolve())

    real_claude = tmp_path / "dotfiles-claude.json"
    _ = real_claude.write_text('{"theme": "light"}\n', encoding="utf-8")
    link_claude = tmp_path / ".claude.json"
    link_claude.symlink_to(real_claude)
    assert folder_trust.ensure_claude_folder_trust(repo, config_path=link_claude)
    assert link_claude.is_symlink()
    assert json.loads(real_claude.read_text(encoding="utf-8"))["projects"][resolved][
        "hasTrustDialogAccepted"
    ]

    broken = tmp_path / "broken-config.toml"
    broken.symlink_to(tmp_path / "does-not-exist.toml")
    assert folder_trust.ensure_codex_folder_trust(repo, config_path=broken) is False
    assert broken.is_symlink()
    assert not broken.exists()

    bad_utf8 = tmp_path / "bad-utf8.json"
    _ = bad_utf8.write_bytes(b"\xff\xfe\x00")
    assert folder_trust.ensure_claude_folder_trust(repo, config_path=bad_utf8) is False

    as_dir = tmp_path / "config-dir"
    as_dir.mkdir()
    assert folder_trust.ensure_codex_folder_trust(repo, config_path=as_dir) is False


def test_dispatch_worker_respects_custom_environ_home(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    custom_home = tmp_path / "custom-home"
    custom_home.mkdir()
    opts = dispatch_worker.DispatchOptions(str(repo), "Check", "investigate", "claude")
    res = dispatch_worker.dispatch_worker(
        opts, runner=fake_herdr([]), environ={"HOME": str(custom_home)}
    )
    assert res.trust_approved is True
    data = json.loads((custom_home / ".claude.json").read_text(encoding="utf-8"))
    assert data["projects"][str(repo.resolve())]["hasTrustDialogAccepted"] is True
    assert not (Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json").exists()


def test_preapprove_remote_trust_claude_codex_and_skips(tmp_path: Path) -> None:
    home, work = tmp_path / "remote-home", tmp_path / "remote-work"
    home.mkdir()
    work.mkdir()
    calls: list[list[str]] = []

    def fake_ssh(argv: Sequence[str]) -> CommandResult:
        calls.append(list(argv))
        skip = {"CLAUDE_CONFIG_DIR", "CODEX_HOME"}
        env = {k: v for k, v in os.environ.items() if k not in skip} | {
            "HOME": str(home)
        }
        d = subprocess.run(
            argv[-1], shell=True, check=False, capture_output=True, text=True, env=env
        )
        return CommandResult(d.returncode, d.stdout, d.stderr)

    host = offload.OffloadHost("desk-a", "desk-a.example", herdr_machine="desk-a-herdr")
    pre, res = offload_local.preapprove_remote_trust, str(work.resolve())
    assert (
        pre(host, "claude", work, ssh=fake_ssh),
        pre(host, "claude", work, ssh=fake_ssh),
    ) == (True, False)
    cl = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    assert cl["projects"][res]["hasTrustDialogAccepted"] is True
    assert (
        pre(host, "codex", work, ssh=fake_ssh),
        pre(host, "codex", work, ssh=fake_ssh),
    ) == (True, False)
    cx = tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert cx["projects"][res]["trust_level"] == "trusted"
    before, no_ssh = (
        len(calls),
        offload.OffloadHost("desk-b", "", herdr_machine="desk-b-herdr"),
    )
    skips = ((host, "agy"), (None, "claude"), (no_ssh, "claude"))
    assert not any(pre(h, k, work, ssh=fake_ssh) for h, k in skips)
    assert len(calls) == before
