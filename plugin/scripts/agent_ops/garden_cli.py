"""CLI parser and entry point for ``agent-ops garden``."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup,
    divisions,
    garden_determinism,
    garden_docs_dispatch,
    garden_escalation_evidence,
    garden_report,
    garden_usage_signals_render,
    token_usage,
)
from agent_ops import garden_escalate as ge

if TYPE_CHECKING:
    import argparse

    from agent_ops import garden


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
    _ = cmd.add_argument(
        "--doc-garden",
        action="store_true",
        help="dispatch doc-garden workers for repos with detected doc drift",
    )


def cmd_garden_args(args: argparse.Namespace) -> int:
    """Build ``GardenOptions`` from parsed CLI args and run ``cmd_garden``."""
    apply = bool(getattr(args, "apply", False))
    doc_garden = bool(getattr(args, "doc_garden", False))
    dry_run = bool(getattr(args, "dry_run", False))
    needs_orch = apply or (doc_garden and not dry_run)
    denied = divisions.require_orchestrator(os.environ) if needs_orch else None
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    raw_t: object = getattr(args, "cache_hit_threshold", None)
    threshold = float(raw_t) if isinstance(raw_t, (int, float)) else None
    opts = replace(garden_report.options_from_args(args), cache_hit_threshold=threshold)
    if esc := ge.resolve_div(getattr(args, "escalate", None)):
        digest = ge.escalate_path(esc, "md")
        if opts.output in (None, digest):
            opts = replace(
                opts, output=digest.parent / "escalation-reports" / digest.name
            )
    return cmd_garden(
        opts,
        json_out=bool(getattr(args, "json_out", False)),
        esc=esc,
        doc_garden=doc_garden,
    )


def _garden_payload(
    opts: garden.GardenOptions,
    res: garden.GardenDigest,
    doc_res: garden_docs_dispatch.DocGardenResult,
) -> dict[str, object]:
    return {
        "since": opts.since,
        "division": opts.division,
        "dry_run": opts.dry_run,
        "report_path": str(res.report_path),
        "notified": res.notified,
        "findings": list(res.findings),
        "doc_garden_dispatched": list(doc_res.dispatched),
        "doc_garden_queued": list(doc_res.queued),
        "doc_garden_failed": list(doc_res.failed),
        "upkeep": res.upkeep.to_dict() if res.upkeep is not None else None,
        "cleanup": res.cleanup.to_dict() if res.cleanup is not None else None,
        "usage_signals": garden_usage_signals_render.report_to_dict(res.usage_signals)
        if res.usage_signals is not None
        else None,
        "usage": token_usage.report_to_dict(res.usage) if res.usage else None,
        "determinism": (
            garden_determinism.report_to_dict(res.determinism)
            if res.determinism
            else None
        ),
    }


def _garden_text_lines(
    opts: garden.GardenOptions,
    res: garden.GardenDigest,
    doc_res: garden_docs_dispatch.DocGardenResult,
) -> list[str]:
    action = "previewed for" if opts.dry_run else "written to"
    note = " (notified oversee)" if res.notified else ""
    out = [f"garden: {len(res.findings)} finding(s) {action} {res.report_path}{note}\n"]
    if res.upkeep is not None and res.upkeep.has_activity:
        out.append(f"  {res.upkeep.summary_line()}\n")
    if res.cleanup is not None:
        out.append(f"  {res.cleanup.summary_line()}\n")
    if line := token_usage.garden_summary_line(res.usage):
        out.append(f"  {line}")
    if line := garden_determinism.garden_summary_line(res.determinism):
        out.append(f"  {line}")
    if doc_res.dispatched:
        verb = "would dispatch" if opts.dry_run else "dispatched"
        out.append(f"  doc-garden {verb}: {', '.join(doc_res.dispatched)}\n")
    if doc_res.queued:
        out.append(f"  doc-garden queued: {', '.join(doc_res.queued)}\n")
    if doc_res.failed:
        out.append(f"  doc-garden failed: {', '.join(doc_res.failed)}\n")
    return [*out, *(f"  - {item}\n" for item in res.findings)]


def cmd_garden(
    opts: garden.GardenOptions,
    *,
    json_out: bool = False,
    esc: str | None = None,
    doc_garden: bool = False,
) -> int:
    """CLI entry point for ``agent-ops garden``."""
    try:
        from agent_ops import garden, garden_plans

        res = garden.run_garden(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    if not opts.dry_run:
        res = replace(res, findings=(*res.findings, *garden_plans.for_garden(opts)))
    target: str | ge.EscalationTarget | None = esc
    if esc and res.usage_signals is not None and not opts.dry_run:
        evidence = garden_escalation_evidence.persist(
            esc,
            res.usage_signals,
            res.findings,
            target_digest=ge.escalate_path(esc, "md"),
            scan_division=opts.division,
        )
        target = ge.EscalationTarget(esc, evidence)
    _ = ge.escalate(target, res.findings, dry_run=opts.dry_run)
    doc_res = (
        garden_docs_dispatch.run_doc_garden(
            esc or opts.division, res.findings, dry_run=opts.dry_run
        )
        if doc_garden
        else garden_docs_dispatch.DocGardenResult(())
    )
    if json_out:
        _ = sys.stdout.write(
            json.dumps(_garden_payload(opts, res, doc_res), indent=2) + "\n"
        )
    else:
        _ = sys.stdout.writelines(_garden_text_lines(opts, res, doc_res))
    if doc_res.failed:
        _ = sys.stderr.write(
            f"agent-ops: doc-garden dispatch failed for: {', '.join(doc_res.failed)}\n"
        )
        return 1
    return 0
