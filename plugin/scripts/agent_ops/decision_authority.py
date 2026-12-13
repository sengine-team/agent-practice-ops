"""Approval authority commands: look up a class, close a brief, record receipts.

Phase 1 observes only: a check that enforce mode would refuse is logged to
events.jsonl and shown to the caller, and the command still runs.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from typing import TYPE_CHECKING, Protocol

from agent_ops import authority, briefs, decision_local, decision_records, divisions
from agent_ops.decision_briefs import open_briefs
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


class EventLog(Protocol):
    def __call__(self, kind: str, **fields: object) -> None: ...


def register(close: argparse.ArgumentParser, table: argparse.ArgumentParser) -> None:
    _ = close.add_argument("brief")
    _ = close.add_argument("--class", dest="class_id", required=True, metavar="ID")
    _ = close.add_argument("--evidence", required=True, help="approval reference")
    add_evidence_source(close)
    _ = table.add_argument("class_id", nargs="?", default="", metavar="CLASS")
    _ = table.add_argument("--list", dest="list_all", action="store_true")
    _ = table.add_argument("--json", dest="json_out", action="store_true")


def add_evidence_source(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument(
        "--evidence-source",
        choices=authority.EVIDENCE_SOURCES,
        default="internal",
        help="external when the only evidence is issue, PR or other outside text",
    )


def _reasons(*reasons: str) -> str:
    return "; ".join(filter(None, reasons))


def grant_for(class_id: str) -> authority.Grant:
    grant = authority.load_table().get(class_id)
    if grant is None:
        msg = f"Unknown action class {class_id!r}. See `agent-ops decisions authority --list`."
        raise ValueError(msg)
    return grant


def _owner_answered(*keys: str) -> bool:
    rows = decision_records.list_decisions()
    return any(row.get("id") in keys and row.get("answer") is not None for row in rows)


def _observed(
    log: EventLog, command: str, key: str, check: tuple[authority.Grant, str, str, str]
) -> str:
    """Log a would-refuse event and return the note shown to the caller."""
    grant, reason, tier, by = check
    if not reason:
        return ""
    rows = [*decision_records.list_decisions(), *open_briefs().values()]
    division = next((field(r, "division") for r in rows if r.get("id") == key), "")
    event = JsonObject(command=command, target=key, action_class=grant.id, by=by)
    event.update(needed=grant.tier, caller=tier, division=division or "general")
    event["reason"] = reason
    log(authority.WOULD_REFUSE, **event)
    return f" Observe mode: enforce would refuse this: {reason}."


def classify(
    args: argparse.Namespace, provenance: JsonObject
) -> authority.Grant | None:
    """Add an optional class, its tier and the evidence source to a qualification."""
    class_id, source = str(args.class_id), str(args.evidence_source)
    if not class_id:
        if source == "external":
            msg = "--evidence-source external needs --class"
            raise ValueError(msg)
        return None
    grant = grant_for(class_id)
    provenance.update(
        {"class": grant.id, "class_tier": grant.tier, "evidence_source": source}
    )
    return grant


def qualify_note(
    log: EventLog, key: str, grant: authority.Grant | None, provenance: JsonObject
) -> str:
    if grant is None:
        return ""
    basis, disposition = field(provenance, "basis"), field(provenance, "disposition")
    reason = _reasons(
        authority.qualify_refusal(grant, basis, disposition),
        authority.evidence_refusal(grant, field(provenance, "evidence_source")),
    )
    return _observed(log, "qualify", key, (grant, reason, "staff", "oversee"))


def local(
    args: argparse.Namespace, decision_id: str | None, now: float, log: EventLog
) -> str:
    grant = grant_for(str(args.class_id) or authority.local_class(str(args.scope)))
    evidence = str(args.brief)
    info = briefs.find_info_brief(evidence, None)
    by = info.division if info is not None else ""
    stamp = authority.receipt(grant.id, "lead", by, evidence, now)
    if decision_id and decision_local.record_local(
        decision_id, evidence, str(args.scope), stamp
    ):
        answered = _owner_answered(decision_id)
        reason = authority.close_refusal(grant, "lead", owner_answered=answered)
        note = _observed(log, "local", decision_id, (grant, reason, "lead", by))
        return f"Recorded division disposition for {args.id} as {grant.id}.{note}"
    msg = "Local disposition requires a current question and verified division evidence for expired-monitor cleanup or a matching Sprawl grant."
    raise ValueError(msg)


def _record_close(brief: briefs.Brief, approval: JsonObject, now: float) -> None:
    path = decision_records.path_for_decisions()
    with divisions.file_lock(path):
        rows = decision_records.list_decisions()
        row = next((item for item in rows if item.get("id") == brief.id), None)
        if row is None:
            row = JsonObject(brief.to_dict(), source="brief", pane="", kind="close")
            rows.append(row)
        row.update(approval=approval, cleared=now, active=False)
        _ = briefs.resolve_brief(brief.id, now=now)
        divisions.write_json_list(path, rows)


def _close(args: argparse.Namespace, now: float, log: EventLog, desk: bool) -> str:
    grant = grant_for(str(args.class_id))
    key, evidence = str(args.brief), str(args.evidence).strip()
    found = [b for b in briefs.list_briefs() if b.id == key and b.severity != "info"]
    if not found or not evidence:
        msg = (
            f"Close requires an open decision or blocker brief ({key}) and --evidence."
        )
        raise ValueError(msg)
    tier, by = authority.caller(os.environ, desk=desk, owner_division=found[0].division)
    answered = _owner_answered(key, evidence)
    source = str(args.evidence_source)
    reason = _reasons(
        authority.close_refusal(grant, tier, owner_answered=answered),
        authority.evidence_refusal(grant, source),
    )
    note = _observed(log, "close", key, (grant, reason, tier, by))
    stamp = authority.receipt(grant.id, tier, by, evidence, now)
    stamp["evidence_source"] = source
    _record_close(found[0], stamp, now)
    return (
        f"Closed {key} as {grant.id} (needs {grant.tier}; approved: {tier} {by}).{note}"
    )


def _render(grant: authority.Grant) -> str:
    state = f"open, draft default; {grant.question}" if grant.question else "settled"
    lines = [f"{grant.id}: {grant.tier} ({state})", f"  {grant.summary}"]
    lines += [f"  requires: {item}" for item in grant.requires]
    sources = grant.source or ("none named; must be filled before enforce",)
    return "\n".join([*lines, *(f"  source: {item}" for item in sources)])


def _show(args: argparse.Namespace) -> str:
    table = authority.load_table()
    if not args.list_all:
        grant = grant_for(str(args.class_id))
        return json.dumps(asdict(grant), indent=2) if args.json_out else _render(grant)
    rows = sorted(table.values(), key=lambda g: (authority.TIERS.index(g.tier), g.id))
    if args.json_out:
        return json.dumps([asdict(grant) for grant in rows], indent=2)
    width = max(len(grant.id) for grant in rows)
    states = {g.id: f"open {g.question.split(':')[0]}" for g in rows if g.question}
    return "\n".join(
        f"{g.id:<{width}}  {g.tier:<6}  {states.get(g.id, 'settled'):<8}  {g.summary}"
        for g in rows
    )


def run(
    command: str,
    args: argparse.Namespace,
    context: tuple[float, EventLog, Callable[[], bool]],
) -> str:
    """Run ``decisions authority`` or ``decisions close``."""
    now, log, desk = context
    return _show(args) if command == "authority" else _close(args, now, log, desk())
