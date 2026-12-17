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
    garden_report,
    garden_scan,
    garden_usage_signals,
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
    div: str, entries: Sequence[Entry], st: Obj, now: float, run: ExecFn
) -> None:
    paused = wake.paused_divisions()
    if div in paused:
        return
    loaded = divisions.load_divisions()
    allowed = garden_report.division_scope(loaded.get(div), loaded) or {div}
    grouped: dict[str, list[Entry]] = {div: []}
    for item in entries:
        owner = div
        if item.key.startswith(garden_usage_signals.POLICY_PREFIX):
            owner = item.key.removeprefix(garden_usage_signals.POLICY_PREFIX).partition(
                "]"
            )[0]
        if owner in allowed:
            grouped.setdefault(owner, []).append(item)
    for owner, items in grouped.items():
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
            div, owner, escalate_path(div, "md"), (*l2, *l3)
        )
        handoff = garden_guardrails.queue_escalation_handoff(
            owner, l2, l3_res, digest, now
        )
        if owner == div:
            st["handoff_id"] = handoff


def escalate(
    division: str | None,
    findings: Sequence[str],
    now: float | None = None,
    dry_run: bool = False,
    exec_fn: ExecFn | None = None,
) -> list[Entry]:
    if not (div := resolve_div(division)):
        return []
    t, target = time.time() if now is None else now, escalate_path(div)
    raw = target.read_text("utf-8") if target.is_file() else ""
    st, k = _obj(jsontypes.loads_object(raw)), f"garden-escalate:{div}:{int(t // 7200)}"
    entries = _advance(findings, _obj(st.get("findings")), t, st.get("pass_key") == k)
    if not dry_run:
        _deliver(div, entries, st, t, exec_fn or garden_scan.default_exec)
        st["pass_key"], st["findings"] = k, {e.key: e._asdict() for e in entries}
        runs.atomic_write(target, json.dumps(st, indent=2) + "\n")
    return entries
