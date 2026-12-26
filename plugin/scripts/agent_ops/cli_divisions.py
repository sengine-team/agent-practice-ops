"""CLI parsers and handlers for ``agent-ops divisions`` and ``agent-ops brief``."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import brief_list_view, brief_proposals, brief_records, briefs, divisions
from agent_ops.brief_records import decision_owned
from agent_ops.briefs import list_briefs as list_briefs
from agent_ops.divisions_git import brief_repo

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


from agent_ops.division_commands import apply_reconcile as _apply_reconcile
from agent_ops.division_commands import cmd_divisions as cmd_divisions
from agent_ops.division_commands import configure_brief_parser as configure_brief_parser
from agent_ops.division_commands import (
    configure_divisions_parser as configure_divisions_parser,
)
from agent_ops.division_commands import out as _out
from agent_ops.division_commands import register_commands as register_commands


def _err(text: str) -> None:
    _ = sys.stderr.write(f"agent-ops: {text}\n")


type MergeOpen = Callable[[briefs.Brief, briefs.Brief], briefs.Brief | None]


def cmd_brief_add(
    item: briefs.BriefInput, now: float, merge_open: MergeOpen | None = None
) -> int:
    """Add a brief, folding it into the open match ``merge_open`` returns."""
    if item.key:
        if reason := divisions.require_orchestrator(os.environ):
            raise ValueError(reason)
        source = divisions.find_division(
            item.source_division, divisions.load_divisions()
        )
        item = replace(
            item,
            division=item.division or brief_proposals.QUEUE,
            source_division=source.name if source else item.source_division,
        )
    division = (
        item.division.strip()
        or os.environ.get("AGENT_OPS_DIVISION", "").strip()
        or os.environ.get("AGENT_RUNS_DIVISION", "").strip()
    )
    if not division:
        _err("Missing --division (and AGENT_OPS_DIVISION is not set).")
        return 2
    loaded = divisions.load_divisions()
    matched = divisions.find_division(division, loaded)
    canonical = matched.name if matched is not None else division
    created = briefs.add_brief(
        replace(item, division=canonical, repo=brief_repo(item.repo, loaded)),
        merge_open=merge_open,
        now=now,
    )
    div = created.division
    _out(f"Recorded {created.id} [{div} | {created.severity}]: {created.title}")
    if divisions.is_chat_session(os.environ):
        _out(
            f"Note: brief add is ledger-only and does not wake {div}; "
            f'route owner orders with: agent-ops handoff add {div} "<title>" "<message>"'
        )
    return 0


def _matches_status(
    item: briefs.Brief, evidence: briefs.WorkEvidence, selected: str, heartbeats: bool
) -> bool:
    if selected == "all":
        return True
    if selected == "resolved" and item.resolved is not None:
        return True
    category = evidence.classify(item)
    if category == selected:
        return True
    return (
        heartbeats and category == "review" and brief_records.is_heartbeat_brief(item)
    )


def cmd_brief_list(
    division: str,
    *,
    status: str = "",
    severities: frozenset[str] = frozenset(),
    view: brief_list_view.list_format.ListView = brief_list_view.list_format.DEFAULT_VIEW,
    filters: tuple[bool, bool] = (False, False),
) -> int:
    """List briefs with deterministic context filtering before applying a safety cap."""
    for_oversee, include_heartbeats = filters
    loaded = divisions.load_divisions()
    target = brief_list_view.resolve_scope(
        division, bypass_env=for_oversee or view.show_all, loaded=loaded
    )
    selected = status or ("all" if view.show_all else "open")
    evidence = briefs.work_evidence()
    if evidence.incomplete:
        _err("Incomplete work evidence: " + ", ".join(evidence.incomplete))
    ledger = list_briefs(target, include_resolved=True, divisions=loaded)
    heartbeats = include_heartbeats and not status
    raw_items = [
        item
        for item in ledger
        if (not severities or item.severity in severities)
        and _matches_status(item, evidence, selected, heartbeats)
    ]
    policy = brief_list_view.list_format.build_brief_policy(
        selected,
        show_all=view.show_all,
        filters=filters,
        target_none=target is None,
        has_explicit_filter=bool(status or severities),
    )
    for line in brief_list_view.render_brief_list(
        raw_items, policy, view, evidence=evidence
    ):
        _out(line)
    return 0


def cmd_brief_resolve(brief_id: str, now: float) -> int:
    """Mark one brief resolved."""
    if decision_owned(
        divisions.read_json_list(divisions.state_path() / "decisions.json"), brief_id
    ):
        _err(
            f"{brief_id} is owned by decisions; use `agent-ops decisions close|answer`."
        )
        return 1
    updated = briefs.resolve_brief(brief_id, now=now)
    if updated is None:
        _err(f"No brief {brief_id}.")
        return 1
    _out(f"Resolved {updated.id} [{updated.division}]: {updated.title}")
    return 0


def _file_brief(
    args: argparse.Namespace, moment: float, merge_open: MergeOpen | None
) -> int:
    sev = briefs.parse_severity(str(getattr(args, "severity", "decision")))
    if sev != "info" and (args.work or args.handoff_id):
        _err("Work and handoff metadata require --severity info")
        return 2
    item = briefs.BriefInput(
        work=args.work,
        handoff_id=args.handoff_id,
        key=args.key,
        source_division=args.source_division,
        backfill=args.backfill,
        division=str(getattr(args, "division", "") or ""),
        title=str(getattr(args, "title", "")),
        summary=str(getattr(args, "summary", "")),
        severity=sev,
        repo=str(getattr(args, "repo", "")),
        run_id=str(getattr(args, "run_id", "")),
    )
    dedupe = not getattr(args, "no_dedupe", False)
    try:
        return cmd_brief_add(item, moment, merge_open if dedupe else None)
    except brief_proposals.BackfillFull as exc:
        _err(str(exc))
        return 3
    except (OSError, ValueError) as exc:
        _err(str(exc))
        return 1


def dispatch_brief(
    args: argparse.Namespace, moment: float, merge_open: MergeOpen | None = None
) -> int:
    """Dispatch ``agent-ops brief <add|list|resolve>`` from parsed CLI args."""
    sub = str(getattr(args, "brief_command", "list"))
    if sub == "add":
        return _file_brief(args, moment, merge_open)
    if sub == "reconcile":
        loaded = divisions.load_divisions()
        target = brief_list_view.resolve_scope(
            str(args.division), bypass_env=False, loaded=loaded
        )
        ledger = list_briefs(target, include_resolved=True, divisions=loaded)
        evidence = briefs.work_evidence()
        if getattr(args, "apply", False):
            return _apply_reconcile(
                ledger, evidence, json_out=bool(getattr(args, "json_out", False))
            )
        _out(
            brief_list_view.reconcile(
                ledger,
                evidence,
                briefs.merged_dispatches(),
                brief_list_view.list_format.view_from_brief_args(args),
            )
        )
        return 0
    if sub == "resolve":
        return cmd_brief_resolve(str(getattr(args, "id", "") or ""), moment)
    filters = (
        bool(getattr(args, "for_oversee", False)),
        bool(getattr(args, "include_heartbeats", False)),
    )
    return cmd_brief_list(
        str(getattr(args, "division", "") or ""),
        status=str(args.status or ""),
        severities=args.severity or frozenset(),
        view=brief_list_view.list_format.view_from_brief_args(args),
        filters=filters,
    )
