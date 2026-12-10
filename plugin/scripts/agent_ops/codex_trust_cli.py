"""``agent-ops trust-codex-hooks``: trust this plugin's own shipped Codex hooks."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from agent_ops.codex_app_server import AppServerError, CodexAppServer
from agent_ops.codex_hook_trust import trust_shipped_hooks

if TYPE_CHECKING:
    import argparse


class _Subcommands(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def register(sub: _Subcommands) -> None:
    """Add ``trust-codex-hooks`` and its options to the ``agent-ops`` subcommands."""
    cmd = sub.add_parser("trust-codex-hooks", help="trust this plugin's Codex hooks")
    _ = cmd.add_argument("--dry-run", action="store_true", help="only report")


def cmd(*, dry_run: bool) -> int:
    """Print what one trust pass did; 0 when every shipped hook ends trusted."""
    try:
        with CodexAppServer() as server:
            report = trust_shipped_hooks(server, dry_run=dry_run)
    except (AppServerError, OSError) as exc:
        print(f"Could not trust agent-ops Codex hooks: {exc}")
        return 1
    for key in report.already:
        print(f"already trusted {key}")
    for key in report.trusted:
        print(f"trusted {key}")
    for key in report.pending if dry_run and not report.problems else ():
        print(f"would trust {key}")
    for problem in report.problems:
        print(f"refused: {problem}")
    if report.problems:
        done = "Trust was written only for the keys marked trusted above"
        print(
            f"{done if report.trusted else 'Trusted nothing'}. Review /hooks in Codex."
        )
        return 1
    return 0
