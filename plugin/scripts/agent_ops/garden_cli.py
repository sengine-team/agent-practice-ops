"""CLI parser and entry point for ``agent-ops garden``."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import cleanup, divisions, garden, garden_report, token_usage
from agent_ops import garden_escalate as ge

if TYPE_CHECKING:
    import argparse


def configure_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops garden`` flags including JSON and cache threshold."""
    garden_report.configure_garden_parser(cmd)
    cleanup.configure_flags(cmd)
    _ = cmd.add_argument("--json", dest="json_out", action="store_true")
    _ = cmd.add_argument(
        "--min-cache-hit-rate",
        dest="cache_hit_threshold",
        type=float,
        help="flag multi-turn sessions below this cache hit rate (0.0-1.0)",
    )
    _ = cmd.add_argument("--escalate", default=None, help="escalate to DIVISION")


def cmd_garden_args(args: argparse.Namespace) -> int:
    """Build ``GardenOptions`` from parsed CLI args and run ``cmd_garden``."""
    apply = bool(getattr(args, "apply", False))
    denied = divisions.require_orchestrator(os.environ) if apply else None
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    raw_t: object = getattr(args, "cache_hit_threshold", None)
    threshold = float(raw_t) if isinstance(raw_t, (int, float)) else None
    opts = replace(garden_report.options_from_args(args), cache_hit_threshold=threshold)
    if esc := ge.resolve_div(getattr(args, "escalate", None)):
        opts = replace(opts, output=opts.output or ge.escalate_path(esc, "md"))
    return cmd_garden(opts, json_out=bool(getattr(args, "json_out", False)), esc=esc)


def cmd_garden(
    opts: garden.GardenOptions, *, json_out: bool = False, esc: str | None = None
) -> int:
    """CLI entry point for ``agent-ops garden``."""
    try:
        res = garden.run_garden(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    _ = ge.escalate(esc, res.findings, dry_run=opts.dry_run)
    if json_out:
        payload = {
            "since": opts.since,
            "division": opts.division,
            "dry_run": opts.dry_run,
            "report_path": str(res.report_path),
            "notified": res.notified,
            "findings": list(res.findings),
            "upkeep": res.upkeep.to_dict() if res.upkeep is not None else None,
            "cleanup": res.cleanup.to_dict() if res.cleanup is not None else None,
            "usage": token_usage.report_to_dict(res.usage) if res.usage else None,
        }
        _ = sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return 0
    action = "previewed for" if opts.dry_run else "written to"
    note = " (notified oversee)" if res.notified else ""
    msg = f"garden: {len(res.findings)} finding(s) {action} {res.report_path}{note}\n"
    _ = sys.stdout.write(msg)
    if res.upkeep is not None and res.upkeep.has_activity:
        _ = sys.stdout.write(f"  {res.upkeep.summary_line()}\n")
    if res.cleanup is not None:
        _ = sys.stdout.write(f"  {res.cleanup.summary_line()}\n")
    if line := token_usage.garden_summary_line(res.usage):
        _ = sys.stdout.write(f"  {line}")
    for item in res.findings:
        _ = sys.stdout.write(f"  - {item}\n")
    return 0
