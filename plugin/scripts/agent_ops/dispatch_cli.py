"""Command-line entry point for worker dispatch."""

from __future__ import annotations

import os
import shlex
import sys
from typing import TYPE_CHECKING

from agent_ops import dispatch_worker, divisions

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from agent_ops import herdr_launch


def cmd_dispatch_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
) -> int:
    """Parse and dispatch one worker request."""
    return cmd_dispatch(dispatch_worker.options_from_args(args, perm_fn))


def cmd_dispatch(opts: dispatch_worker.DispatchOptions) -> int:
    """CLI entry point for ``agent-ops dispatch``."""
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    try:
        res = dispatch_worker.dispatch_worker(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    if res.error:
        _ = sys.stderr.write(f"agent-ops: {res.error}\n")
        return 1
    trust = " (approved folder trust)" if res.trust_approved else ""
    host = f"{res.kind}, {res.model}" if res.model else res.kind
    _ = sys.stdout.write(
        f"dispatched {res.agent} ({host}, {res.mode}) in "
        f"{res.workspace} / {res.pane} for {res.repo.name} "
        f"[division: {res.division}]{trust}{res.fallback and '. ' + res.fallback}\n"
    )
    if res.waiting_on_prompt:
        _ = sys.stdout.write(
            f"Pane {res.pane} ({res.agent}) is waiting on a startup prompt. "
            f"Inspect with `herdr agent read {res.agent} --source visible`; "
            f"approve folder trust with `herdr agent send-keys {res.agent} y enter` (or `enter`), "
            f"escalating hooks/auth prompts to the owner.\n"
            f"Then send the brief: herdr agent prompt {res.agent} {shlex.quote(res.brief)}\n"
        )
    return 0
