"""``agent-ops trust-codex-hooks``: trust owner-local plugins' own shipped Codex hooks."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops.codex_app_server import AppServerError, CodexAppServer, app_server_home
from agent_ops.codex_hook_files import trust_user_hooks
from agent_ops.codex_hook_gate import codex_config_lock, launch_preflight
from agent_ops.codex_hook_trust import AGENT_OPS, trust_shipped_hooks
from agent_ops.codex_local_plugins import (
    NotLocalPlugin,
    local_plugin,
    local_plugin_ids,
)
from agent_ops.codex_plugin_tree import managed_agent_ops
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    from agent_ops.codex_hook_trust import AppServer, TrustReport
    from agent_ops.codex_plugin_tree import ShippedPlugin


class _Subcommands(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def register(sub: _Subcommands) -> None:
    cmd = sub.add_parser("trust-codex-hooks", help="trust local plugins' Codex hooks")
    _ = cmd.add_argument("--dry-run", action="store_true", help="only report")
    _ = cmd.add_argument(
        "--plugin",
        action="append",
        default=[],
        metavar="ID",
        help="name@marketplace of an owner-local plugin (repeatable)",
    )
    _ = cmd.add_argument(
        "--all-local",
        action="store_true",
        help="every enabled owner-local plugin and user hooks.json",
    )
    _ = cmd.add_argument(
        "--launch-dir",
        type=Path,
        metavar="DIR",
        help="reconcile and verify hooks for a Codex launch in DIR",
    )


def _resolve(plugin_id: str, home: Path, *, named: bool) -> ShippedPlugin:
    return (
        local_plugin(plugin_id, home)
        if named or plugin_id != AGENT_OPS.plugin_id
        else AGENT_OPS
    )


def _print(plugin_id: str, report: TrustReport, *, dry_run: bool) -> None:
    for key in report.already:
        print(f"already trusted {key}")
    for problem in report.stale:
        print(f"trusted earlier, not re-checked now: {problem}")
    for key in report.trusted:
        print(f"trusted {key}")
    for key in report.pending if dry_run and not report.problems else ():
        print(f"would trust {key}")
    for problem in report.problems:
        print(f"refused: {problem}")
    if report.problems:
        done = "Trust was written only for the keys marked trusted above"
        what = done if report.trusted else "Trusted nothing"
        print(f"{plugin_id}: {what}. Review /hooks in Codex.")


def _trust_all(
    server: AppServer, ids: Sequence[str], home: Path, *, dry_run: bool, named: bool
) -> int:
    failed = 0
    for plugin_id in ids or [AGENT_OPS.plugin_id]:
        try:
            plugin = _resolve(plugin_id, home, named=named)
        except NotLocalPlugin as exc:
            print(f"refused: {plugin_id}: {exc}. Only owner-local plugins are trusted.")
            failed += 1
            continue
        if not (plugin.root / plugin.hooks_file).is_file():
            print(f"{plugin_id}: ships no Codex hooks")
            continue
        report = trust_shipped_hooks(server, plugin, dry_run=dry_run, strict=not named)
        _print(plugin_id, report, dry_run=dry_run)
        failed += bool(report.problems)
    return 1 if failed else 0


def _trust_user(server: AppServer, home: Path, *, dry_run: bool) -> int:
    hooks_path = home / "hooks.json"
    report = trust_user_hooks(server, hooks_path, dry_run=dry_run)
    _print(str(hooks_path), report, dry_run=dry_run)
    return 1 if report.problems else 0


def _run(
    server: AppServer, plugins: Sequence[str], *, dry_run: bool, all_local: bool
) -> int:
    home = app_server_home(server)
    ids = [*plugins, *(local_plugin_ids(home) if all_local else ())]
    user_exists = (home / "hooks.json").exists() or (home / "hooks.json").is_symlink()
    if all_local and not ids and not user_exists:
        print("No enabled owner-local plugins; trusted nothing.")
        return 0
    named = bool(ids)
    if not named and not all_local and (home / "config.toml").is_file():
        ids = [name for name in local_plugin_ids(home) if managed_agent_ops(name)]
    failed = (
        _trust_all(server, list(dict.fromkeys(ids)), home, dry_run=dry_run, named=named)
        if ids or not all_local
        else 0
    )
    if all_local:
        failed |= _trust_user(server, home, dry_run=dry_run)
    return 1 if failed else 0


def cmd(*, dry_run: bool, plugins: Sequence[str] = (), all_local: bool = False) -> int:
    """Verify and trust shipped hooks for the active Agent Ops bundle by default."""
    try:
        with codex_config_lock(), CodexAppServer() as server:
            return _run(server, plugins, dry_run=dry_run, all_local=all_local)
    except NotLocalPlugin as exc:
        print(f"Could not read the Codex config: {exc}")
        return 2
    except (AppServerError, OSError) as exc:
        print(f"Could not trust Codex hooks: {exc}")
        return 1


def cmd_args(args: argparse.Namespace) -> int:
    plugins: object = getattr(args, "plugin", [])
    launch_dir: object = getattr(args, "launch_dir", None)
    if isinstance(launch_dir, Path):
        if args.dry_run or plugins or args.all_local:
            print(
                "--launch-dir cannot be combined with --dry-run, --plugin or --all-local"
            )
            return 2
        return launch_preflight(launch_dir)
    return cmd(
        dry_run=bool(getattr(args, "dry_run", False)),
        plugins=[str(p) for p in plugins] if is_list(plugins) else [],
        all_local=bool(getattr(args, "all_local", False)),
    )
