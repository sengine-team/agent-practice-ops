"""Command-line entry point for worker dispatch."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from agent_ops import dispatch_gate, dispatch_worker, divisions, herdr_launch

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


def configure_dispatch_parser(
    cmd: argparse.ArgumentParser, kinds: tuple[str, ...]
) -> None:
    """Register ``agent-ops dispatch`` flags on ``cmd``."""
    _ = cmd.add_argument("repo", help="target repository path or project name")
    _ = cmd.add_argument("task", help="concise task brief for the worker")
    _ = cmd.add_argument(
        "--mode", choices=dispatch_worker.DISPATCH_MODES, default="build", help="mode"
    )
    _ = cmd.add_argument(
        "--kind", choices=kinds, default=None, help="host kind (auto if omitted)"
    )
    _ = cmd.add_argument("--model", help="native model ID for the selected host")
    _ = cmd.add_argument(
        "--strength",
        choices=("light", "balanced", "max", "frontier", "fast"),
        help="model tier for quota selection or an agy build/garden worker (fast aliases light)",
    )
    _ = cmd.add_argument(
        "--effort",
        choices=("low", "medium", "high", "xhigh"),
        help="reasoning effort (high selects Neon High for agy build/garden workers)",
    )
    _ = cmd.add_argument(
        "--codex-config",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="repeatable Codex -c override for this launch only (codex workers)",
    )
    cmd.epilog = dispatch_worker.MODEL_HELP
    _ = cmd.add_argument(
        "--name", default="", help="optional descriptive worker and tab name"
    )
    _ = cmd.add_argument("--permissions", choices=herdr_launch.PERMISSION_LEVELS)
    _ = cmd.add_argument("--interactive", action="store_true", help="int:<slug> tab")
    dispatch_worker.add_offload_flags(cmd)
    dispatch_gate.add_flags(cmd)


def cmd_dispatch_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
    link_fn: Callable[[str, str], tuple[str, ...]] | None = None,
) -> int:
    """Parse and dispatch one worker request."""
    opts = dispatch_worker.options_from_args(args, perm_fn)
    return cmd_dispatch(opts) if link_fn is None else cmd_dispatch(opts, link_fn)


def cmd_dispatch(
    opts: dispatch_worker.DispatchOptions,
    link_fn: Callable[[str, str], tuple[str, ...]] | None = None,
) -> int:
    """CLI entry point for ``agent-ops dispatch``."""
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    if opts.mode == "investigate" and dispatch_worker.FILE_OUTPUT.search(opts.task):
        _ = sys.stderr.write(
            "agent-ops: warning: Investigate mode is read-only. Findings go in the division brief. Use build mode if you need a report saved to disk.\n"
        )
    try:
        res = dispatch_gate.dispatch(opts)
    except (OSError, TypeError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    if res.policy_note:
        _ = sys.stdout.write(f"{res.policy_note}\n")
    if res.error:
        _ = sys.stderr.write(f"agent-ops: {res.error}\n")
        return 1
    if res.dry_run or res.queued:
        return 0
    if link_fn is not None and (linked := link_fn(opts.task, res.dispatch_id)):
        _ = sys.stdout.write(
            f"linked {res.dispatch_id} to handoff {', '.join(linked)}\n"
        )
    trust = " (approved folder trust)" if res.trust_approved else ""
    host = f"{res.kind}, {res.model}" if res.model else res.kind
    _ = sys.stdout.write(
        f"dispatched {res.agent} ({host}, {res.mode}) in "
        f"{res.workspace} / {res.pane} for {res.repo.name} "
        f"[division: {res.division}]{trust}{res.fallback and '. ' + res.fallback}\n"
    )
    if res.waiting_on_prompt:
        _ = sys.stdout.write(
            f"Pane {res.pane} ({res.agent}) is waiting on a startup prompt{dispatch_worker.waiting_suffix(res.policy_note)}.\n"
        )
    return 0
