"""Command-line interface for priority preemption (``pause`` and ``resume --preempted``)."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import TYPE_CHECKING, Protocol

from agent_ops import preempt, preempt_format, preempt_store, priority
from agent_ops.declare import DEFAULT_DRAIN_GRACE_S

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def register(sub: _SubParsers) -> None:
    """Register ``agent-ops pause`` on the top-level CLI parser."""
    cmd = sub.add_parser(
        "pause",
        help="cleanly pause/drain lower-priority work streams at a safe checkpoint",
    )
    _ = cmd.add_argument(
        "--below",
        choices=tuple(priority.LEVELS),
        default="",
        help="pause/drain divisions, runs, and local dispatches strictly below this level",
    )
    _ = cmd.add_argument("--reason", default="", help="reason recorded with the pause")
    _ = cmd.add_argument(
        "--trigger", default="", help="queue, dispatch, or run id for automatic resume"
    )
    _ = cmd.add_argument(
        "--grace",
        type=float,
        default=DEFAULT_DRAIN_GRACE_S,
        help="drain grace period in seconds for parallel runs",
    )
    _ = cmd.add_argument(
        "--dry-run", action="store_true", help="preview targets without pausing"
    )
    _ = cmd.add_argument(
        "--status",
        action="store_true",
        dest="pause_status",
        help="show active preemptions",
    )
    _ = cmd.add_argument("--json", action="store_true", dest="json_out")


def add_resume_flags(resume: argparse.ArgumentParser) -> None:
    """Add preemption resume flags to ``agent-ops resume``."""
    _ = resume.add_argument(
        "--preempted",
        action="store_true",
        help="resume divisions, runs, and dispatches paused by preemption",
    )
    _ = resume.add_argument(
        "--trigger",
        default="",
        help="resume only the preemption bound to this trigger id",
    )
    _ = resume.add_argument("--json", action="store_true", dest="json_out")


def _emit_status(*, json_out: bool, out: Callable[[str], None]) -> int:
    records = preempt_store.load_records()
    if json_out:
        out(json.dumps({"preemptions": [asdict(r) for r in records]}, indent=2))
        return 0
    for line in preempt_format.format_status(records):
        out(line)
    return 0


def _emit_preempt(
    result: preempt.PreemptResult, *, json_out: bool, out: Callable[[str], None]
) -> int:
    if json_out:
        payload: dict[str, object] = {
            "dry_run": result.dry_run,
            "reused": result.reused,
            "record": asdict(result.record) if result.record else None,
            "notes": list(result.notes),
        }
        out(json.dumps(payload, indent=2))
        return 0
    for line in preempt_format.format_preempt(result):
        out(line)
    return 0


def cmd_pause(
    args: argparse.Namespace,
    now: float,
    out: Callable[[str], None] = print,
    err: Callable[[str], None] = print,
) -> int:
    """Run ``agent-ops pause``."""
    json_out = getattr(args, "json_out", False) is True
    if getattr(args, "pause_status", False):
        return _emit_status(json_out=json_out, out=out)
    below = str(getattr(args, "below", "") or "")
    if not below:
        err("agent-ops pause: pass --below <high|normal|low> or --status.")
        return 2
    opts = preempt.PreemptOptions(
        below=below,
        reason=str(getattr(args, "reason", "") or ""),
        trigger_id=str(getattr(args, "trigger", "") or ""),
        grace_s=float(getattr(args, "grace", DEFAULT_DRAIN_GRACE_S)),
        dry_run=bool(getattr(args, "dry_run", False)),
        now=now,
    )
    return _emit_preempt(preempt.preempt_below(opts), json_out=json_out, out=out)


def cmd_resume_preempted(
    args: argparse.Namespace,
    now: float,
    out: Callable[[str], None] = print,
) -> int:
    """Run ``agent-ops resume --preempted``."""
    trigger = str(getattr(args, "trigger", "") or "")
    result = preempt.resume_preempted(trigger_id=trigger, now=now)
    if getattr(args, "json_out", False):
        out(json.dumps(asdict(result), indent=2))
        return 0
    for line in preempt_format.format_resume(result):
        out(line)
    return 0
