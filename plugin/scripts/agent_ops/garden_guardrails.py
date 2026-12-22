"""Level-3 guardrail build dispatch for ``agent-ops garden --escalate``."""

from __future__ import annotations

import json
import re
import time
from hashlib import sha256
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import (
    divisions,
    garden_docs,
    garden_docs_dispatch,
    wake,
)
from agent_ops.jsontypes import JsonObject as Obj

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.garden_escalate import Entry
    from agent_ops.garden_host import ExecFn

_COOLDOWN_S = 7 * 86400.0
_REPO_RE = re.compile(r"\A([\w.-]+): ")


class Level3Result(NamedTuple):
    fallback: list[Entry]
    remaining: list[Entry]
    dispatched: tuple[str, str, str] | None = None


def _active_cooldown(st: Obj, now: float) -> dict[str, float]:
    raw = st.get("guardrails")
    if not isinstance(raw, Obj):
        return {}
    return {
        k: float(v)
        for k, v in raw.items()
        if isinstance(v, (int, float))
        and not isinstance(v, bool)
        and now - float(v) < _COOLDOWN_S
    }


def _division_repo(div_name: str, text: str = "") -> str | None:
    """Pick the repo a finding's ``<repo>: `` prefix names, else the division's own."""
    found = divisions.find_division(div_name, divisions.load_divisions())
    if found is None:
        return None
    named = "".join(_REPO_RE.findall(text))
    if named.startswith(found.repo_prefixes):
        return named
    listed = {r.name: str(r) for r in found.repos}
    own = (named, found.name, f"{found.name}-ops")
    if match := next(filter(None, map(listed.get, own)), None):
        return match
    if found.cwd is not None and (found.cwd / ".git").exists():
        return str(found.cwd)
    if f"{found.name}-ops".startswith(found.repo_prefixes):
        return f"{found.name}-ops"
    return str(found.repos[0]) if found.repos else None


def _task_text(item: Entry) -> str:
    since = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(item.first_seen))
    head = (
        f"Recurring garden finding ({item.passes} passes since {since}): {item.text}."
    )
    if item.key.startswith("skills:"):
        return f"{head} Follow prune-agent-prose on that skill file and move enforceable prose into lints or tests until it is back under the threshold."
    return f"{head} Follow garden-guardrails and add the lowest-layer check that would have caught it."


def _dispatch_guardrail(
    div: str,
    partitioned: tuple[Sequence[Entry], Sequence[Entry]],
    st: Obj,
    now: float,
    run: ExecFn,
) -> Level3Result:
    """Dispatch at most one owned level-3 guardrail worker and keep remaining entries."""
    own_rows, other_rows = partitioned
    recent = _active_cooldown(st, now)
    own = [item for item in own_rows if item.key not in recent]
    rest_other = [item for item in other_rows if item.key not in recent]
    for item in rest_other:
        recent[item.key] = now
    st["guardrails"] = recent
    if not own:
        return Level3Result([], rest_other)
    item = own[0]
    if not (repo := _division_repo(div, item.text)):
        return Level3Result(own, rest_other)
    res = run(
        [
            "agent-ops",
            "dispatch",
            repo,
            _task_text(item),
            "--mode=build",
            "--scope=existing-module-fix",
            "--receipt",
        ],
        None,
    )
    recent[item.key] = now
    st["guardrails"] = recent
    if (
        res.returncode
        or (receipt := garden_docs_dispatch.read_dispatch_receipt(res.stdout, repo))
        is None
    ):
        return Level3Result([item], [*own[1:], *rest_other])
    verb, dispatched_id = receipt
    return Level3Result([], [*own[1:], *rest_other], (dispatched_id, item.key, verb))


def dispatch_level3(
    div: str,
    partitioned: tuple[Sequence[Entry], Sequence[Entry]],
    st: Obj,
    now: float,
    run: ExecFn,
) -> Level3Result:
    """Dispatch level-3 doc-garden and guardrail workers; preserve remaining entries."""
    own_rows, other_rows = partitioned
    doc_rows = [item for item in own_rows if garden_docs.is_doc_finding(item.key)]
    guard_rows = [item for item in own_rows if not garden_docs.is_doc_finding(item.key)]
    failed_docs = garden_docs_dispatch.dispatch_doc_garden(div, doc_rows, st, now, run)
    guard = _dispatch_guardrail(div, (guard_rows, other_rows), st, now, run)
    return Level3Result(
        [*failed_docs, *guard.fallback], guard.remaining, guard.dispatched
    )


def _preview(label: str, rows: Sequence[Entry]) -> str:
    if not rows:
        return ""
    top = "; ".join(e.key for e in rows[:5])
    tail = f" (+{len(rows) - 5} more)" if len(rows) > 5 else ""
    return f"{label} ({len(rows)}): {top}{tail}"


def _escalation_fingerprint(l2: Sequence[Entry], l3: Level3Result) -> str:
    groups = [
        sorted({entry.key for entry in rows})
        for rows in (l2, l3.fallback, l3.remaining)
    ]
    identity = (groups, l3.dispatched[1] if l3.dispatched else None)
    return sha256(json.dumps(identity).encode()).hexdigest()[:16]


def queue_escalation_handoff(
    div: str,
    l2: Sequence[Entry],
    l3: Level3Result,
    digest: Path,
    now: float,
) -> str | None:
    """Queue one escalation handoff for the L2/L3 findings and dispositions."""
    if not any((l2, l3.dispatched, l3.fallback, l3.remaining)):
        return None
    parts = [
        _preview("L2", l2),
        (
            f"L3 {l3.dispatched[2]} {l3.dispatched[0]}: {l3.dispatched[1]}"
            if l3.dispatched is not None
            else ""
        ),
        _preview("L3 fallback", l3.fallback),
        _preview("L3 remaining", l3.remaining),
        f"Digest: {digest}",
    ]
    l3_count = len(l3.remaining) + len(l3.fallback) + int(l3.dispatched is not None)
    hid = f"h-garden-esc-{div.replace('/', '_')}-{_escalation_fingerprint(l2, l3)}"
    title = f"Garden escalation ({len(l2)} L2, {l3_count} L3)"
    body = "\n".join(line for line in parts if line)
    new_id = wake.queue_handoff(
        wake.HandoffInput(div, title, body, priority="normal"), now=now, receipt=hid
    ).id
    own = re.compile(rf"h-garden-esc-{re.escape(div.replace('/', '_'))}-[0-9a-f]{{16}}")
    _ = wake.supersede_handoffs(div, own, new_id, now)
    return new_id
