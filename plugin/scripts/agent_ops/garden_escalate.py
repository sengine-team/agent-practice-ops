"""Consecutive-pass escalation for ``agent-ops garden --escalate``."""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import (
    briefs,
    divisions,
    garden_comms,
    garden_escalation_evidence,
    garden_guardrails,
    garden_recurrence_batch,
    garden_scan,
    jsontypes,
    paths,
    runs,
    wake,
)
from agent_ops.jsontypes import JsonObject as Obj

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.garden_host import ExecFn

_COUNT_RE = re.compile(r"(?:^|\s)x\d+\b")


class Entry(NamedTuple):
    key: str
    text: str
    passes: int
    first_seen: float


class EscalationTarget(NamedTuple):
    division: str
    evidence: Path


def resolve_div(raw: object) -> str | None:
    s = raw.strip() if isinstance(raw, str) else ""
    found = divisions.find_division(s, divisions.load_divisions()) if s else None
    return found.name if found else (s or None)


def escalate_path(div: str, ext: str = "json") -> Path:
    stem = "escalate" if ext == "md" else "escalation"
    return paths.state_dir() / "garden" / f"{stem}-{div.replace('/', '_')}.{ext}"


def _obj(raw: object) -> Obj:
    return raw if isinstance(raw, Obj) else Obj()


# A blocked pane's last line carries counters and timers, so it is not identity.
_TAIL = " \u2014 last line: "


def _advance(rows: Sequence[str], prev: Obj, now: float, same: bool) -> list[Entry]:
    seen: dict[str, Entry] = {}
    for line in rows:
        k = (
            ""
            if garden_escalation_evidence.skip_finding(line)
            else " ".join(_COUNT_RE.sub("", line.split(_TAIL)[0]).split())
        )
        if not k or k in seen:
            continue
        p, f = (old := _obj(prev.get(k))).get("passes"), old.get("first_seen")
        n = p if type(p) is int else 0
        t0 = float(f) if type(f) is int or isinstance(f, float) else now
        seen[k] = Entry(k, line, n if same and n else n + 1, t0)
    return list(seen.values())


# Merge conflicts, unactioned handoffs and unacked inboxes need their owner, not a builder.
_NOT_GUARDRAIL_WORK = ("dispatch-worktree:", "handoff: ", "comms: unacked inbox")


def file_level3_brief(div: str, item: Entry, now: float) -> str | None:
    t = f"Garden guardrail needed: {item.key}"
    if any(b.severity == "decision" and b.title == t for b in briefs.list_briefs(div)):
        return None
    msg = f"{item.text} ({item.passes} passes since {time.strftime('%Y-%m-%d %H:%M', time.gmtime(item.first_seen))} UTC). Pick a layer 1-3 guardrail under garden-guardrails."
    return briefs.add_brief(briefs.BriefInput(div, t, msg, "decision"), now=now).id


def run_level3(
    div: str, rows: list[Entry], st: Obj, now: float, run: ExecFn
) -> garden_guardrails.Level3Result:
    loaded = divisions.load_divisions()
    own: list[Entry] = []
    other: list[Entry] = []
    for item in rows:
        target = (
            own
            if not item.key.startswith(_NOT_GUARDRAIL_WORK)
            and garden_comms.finding_owner(item.key, item.text, div, loaded) == div
            else other
        )
        target.append(item)
    result = garden_guardrails.dispatch_level3(div, (own, other), st, now, run)
    filed = [item for item in result.fallback if file_level3_brief(div, item, now)]
    return garden_guardrails.Level3Result(filed, result.remaining, result.dispatched)


def _deliver(
    target: EscalationTarget, entries: Sequence[Entry], st: Obj, now: float, run: ExecFn
) -> None:
    div = target.division
    paused = wake.paused_divisions()
    if div in paused:
        return
    regular = garden_recurrence_batch.queue_reviews(
        entries, paused, now, garden_escalation_evidence.review_owner
    )
    for owner, items in garden_escalation_evidence.group_entries(div, regular).items():
        if owner in paused:
            continue
        with briefs.skipping_unreadable():
            l2 = [e for e in items if e.passes == 2]
            l3 = [e for e in items if e.passes >= 3]
            l3_res = (
                run_level3(owner, l3, st, now, run)
                if l3
                else garden_guardrails.Level3Result([], [])
            )
            digest = garden_escalation_evidence.handoff_digest(
                div, owner, target.evidence, (*l2, *l3)
            )
            handoff = garden_guardrails.queue_escalation_handoff(
                owner, l2, l3_res, digest, now
            )
            if owner == div:
                st["handoff_id"] = handoff


def escalate(
    division: str | EscalationTarget | None,
    findings: Sequence[str],
    now: float | None = None,
    dry_run: bool = False,
    exec_fn: ExecFn | None = None,
) -> list[Entry]:
    name = division.division if isinstance(division, EscalationTarget) else division
    if not (div := resolve_div(name)):
        return []
    t, target = time.time() if now is None else now, escalate_path(div)
    raw = target.read_text("utf-8") if target.is_file() else ""
    st, k = _obj(jsontypes.loads_object(raw)), f"garden-escalate:{div}:{int(t // 7200)}"
    entries = _advance(findings, _obj(st.get("findings")), t, st.get("pass_key") == k)
    if not dry_run:
        evidence = (
            division.evidence
            if isinstance(division, EscalationTarget)
            else escalate_path(div, "md")
        )
        _deliver(
            EscalationTarget(div, evidence),
            entries,
            st,
            t,
            exec_fn or garden_scan.default_exec,
        )
        st["pass_key"], st["findings"] = k, {e.key: e._asdict() for e in entries}
        runs.atomic_write(target, json.dumps(st, indent=2) + "\n")
    return entries
