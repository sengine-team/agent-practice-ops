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

_COUNT_RE, _SKIP = re.compile(r"(?:^|\s)x\d+\b"), ("brief [", "stale brief [")


class Entry(NamedTuple):
    key: str
    text: str
    passes: int
    first_seen: float


class EscalationTarget(NamedTuple):
    division: str
    digest: Path | None


def resolve_div(raw: object) -> str | None:
    s = raw.strip() if isinstance(raw, str) else ""
    found = divisions.find_division(s, divisions.load_divisions()) if s else None
    return found.name if found else (s or None)


def escalate_path(div: str, ext: str = "json") -> Path:
    stem = "escalate" if ext == "md" else "escalation"
    return paths.state_dir() / "garden" / f"{stem}-{div.replace('/', '_')}.{ext}"


def _obj(raw: object) -> Obj:
    return raw if isinstance(raw, Obj) else Obj()


def _advance(rows: Sequence[str], prev: Obj, now: float, same: bool) -> list[Entry]:
    seen: dict[str, Entry] = {}
    for line in rows:
        k = "" if line.startswith(_SKIP) else " ".join(_COUNT_RE.sub("", line).split())
        if not k or k in seen:
            continue
        p, f = (old := _obj(prev.get(k))).get("passes"), old.get("first_seen")
        n = p if type(p) is int else 0
        t0 = float(f) if type(f) is int or isinstance(f, float) else now
        seen[k] = Entry(k, line, n if same and n else n + 1, t0)
    return list(seen.values())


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
            if not item.key.startswith("dispatch-worktree:")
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
    paused = wake.paused_divisions()
    if target.division in paused:
        return
    for owner, items in garden_escalation_evidence.group_entries(
        target.division, entries
    ).items():
        if owner in paused:
            continue
        l2 = [e for e in items if e.passes == 2]
        l3 = [e for e in items if e.passes >= 3]
        l3_res = (
            run_level3(owner, l3, st, now, run)
            if l3
            else garden_guardrails.Level3Result([], [])
        )
        digest = garden_escalation_evidence.handoff_digest(
            target.division, owner, target.digest, (*l2, *l3)
        )
        handoff = garden_guardrails.queue_escalation_handoff(
            owner, l2, l3_res, digest, now
        )
        if owner == target.division:
            st["handoff_id"] = handoff


def escalate(
    division: str | EscalationTarget | None,
    findings: Sequence[str],
    now: float | None = None,
    dry_run: bool = False,
    exec_fn: ExecFn | None = None,
) -> list[Entry]:
    if isinstance(division, EscalationTarget):
        recipient = division
    elif div := resolve_div(division):
        recipient = EscalationTarget(div, escalate_path(div, "md"))
    else:
        return []
    div = recipient.division
    t, target = time.time() if now is None else now, escalate_path(div)
    raw = target.read_text("utf-8") if target.is_file() else ""
    st, k = _obj(jsontypes.loads_object(raw)), f"garden-escalate:{div}:{int(t // 7200)}"
    entries = _advance(findings, _obj(st.get("findings")), t, st.get("pass_key") == k)
    if not dry_run:
        _deliver(recipient, entries, st, t, exec_fn or garden_scan.default_exec)
        st["pass_key"], st["findings"] = k, {e.key: e._asdict() for e in entries}
        runs.atomic_write(target, json.dumps(st, indent=2) + "\n")
    return entries
