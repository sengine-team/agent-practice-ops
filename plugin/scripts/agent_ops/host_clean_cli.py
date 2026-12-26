"""CLI for ``agent-ops host-clean``: one host cleans only itself."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_tmp, divisions, host_clean, host_config
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    import argparse


def configure_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops host-clean`` flags on ``cmd``."""
    cmd.description = (
        "Clean this host only: its merged offload workspaces and dispatch "
        "branches, stale worktree records of its warm clones, agentless panes "
        "left in removable workspaces, dead agent-ops tmp, and clean-scratch "
        "when installed. Needs no peers. Previews unless --apply is given."
    )
    add = cmd.add_argument
    _ = add("--apply", action="store_true", help="delete what the preview lists")
    _ = add("--json", dest="json_out", action="store_true", help="JSON report")
    _ = add(
        "--light",
        action="store_true",
        help="lightweight pass: dead tmp and stale locks/sockets only",
    )
    _ = add("--no-fetch", action="store_true", help="skip git fetch of warm clones")
    _ = add("--no-scratch", action="store_true", help="skip clean-scratch")
    _ = add("--config", type=Path, default=None, help="host.toml path")


def _scratch_clash(config: Path, roots: tuple[Path, ...]) -> str:
    try:
        parsed: dict[str, object] = tomllib.loads(config.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return ""
    for name in ("fast_tmp", "disk_scratch"):
        table = parsed.get(name)
        raw = table.get("path") if host_clean.is_table(table) else None
        base = Path(raw).expanduser() if isinstance(raw, str) and raw else None
        if base is not None and any(r.is_relative_to(base) for r in roots):
            return f"[{name}] path {base} holds a workspace root; clean-scratch skipped"
    return ""


def _scratch(
    apply: bool, config: Path, roots: tuple[Path, ...]
) -> tuple[list[str], list[str]]:
    if clash := _scratch_clash(config, roots):
        return [], [clash]
    exe = shutil.which("clean-scratch")
    if exe is None:
        return ["clean-scratch: not installed, skipped"], []
    flag = "--apply" if apply else "--dry-run"
    done = make_runner(exe, seconds=600.0)([flag, "--config", str(config)])
    lines = [f"clean-scratch: {ln}" for ln in done.stdout.splitlines() if ln.strip()]
    if done.returncode != 0:
        return lines, [f"clean-scratch exited {done.returncode}: {done.stderr.strip()}"]
    return lines, []


def cmd_args(args: argparse.Namespace) -> int:
    """CLI entry point for ``agent-ops host-clean``."""
    if (denied := divisions.require_orchestrator(os.environ)) is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    apply = bool(getattr(args, "apply", False))
    light = bool(getattr(args, "light", False))
    raw_config: object = getattr(args, "config", None)
    config = (
        raw_config if isinstance(raw_config, Path) else host_config.host_config_path()
    )
    tmp = cleanup_tmp.clean_host_tmp(
        host_config.load_host_config(config), dry_run=not apply
    )
    if light:
        rep = host_clean.HostCleanReport(dry_run=not apply)
        scratch, scratch_errors = [], []
    else:
        cfg = host_clean.load_config(config)
        runners = host_clean.default_runners(fetch=not getattr(args, "no_fetch", False))
        rep = host_clean.run_host_clean(cfg, runners, dry_run=not apply)
        scratch, scratch_errors = (
            ([], [])
            if getattr(args, "no_scratch", False)
            else _scratch(apply, config, cfg.workspace_roots)
        )
        if not cfg.workspace_roots and cfg.warm_root is None:
            rep.notes.append(f"no [host_clean] table in {config}: workspaces skipped")
    rep.errors.extend((*tmp.errors, *scratch_errors))
    tmp_lines = [str(p) for p in tmp.removed]
    if getattr(args, "json_out", False):
        body = {
            **vars(rep),
            "tmp": tmp_lines,
            "tmp_retained": [str(p) for p in tmp.retained],
            "scratch": scratch,
        }
        _ = sys.stdout.write(json.dumps(body, indent=2) + "\n")
    else:
        rep.kept.extend(f"tmp {p}" for p in tmp.retained)
        _write_text(rep, tmp_lines, scratch)
    for err in rep.errors:
        _ = sys.stderr.write(f"agent-ops host-clean: failed: {err}\n")
    return 1 if rep.errors else 0


def _write_text(
    rep: host_clean.HostCleanReport, tmp: list[str], scratch: list[str]
) -> None:
    verb = "would remove" if rep.dry_run else "removed"
    close = "would close" if rep.dry_run else "closed"
    _ = sys.stdout.write(
        f"host-clean: {verb} {len(rep.removed)} workspace(s), "
        f"{len(rep.branches)} branch(es), {len(tmp)} tmp path(s); "
        f"{close} {len(rep.panes)} pane(s); kept {len(rep.kept)} workspace(s)\n"
    )
    groups = (
        (f"{verb} workspace", rep.removed),
        (f"{verb} branch", rep.branches),
        ("stale worktrees", rep.pruned),
        (f"{close} pane", rep.panes),
        (f"{verb} tmp", tmp),
        ("kept", rep.kept),
        ("note", rep.notes),
    )
    for label, items in groups:
        for item in items:
            _ = sys.stdout.write(f"host-clean: {label} {item}\n")
    for line in scratch:
        _ = sys.stdout.write(f"{line}\n")
