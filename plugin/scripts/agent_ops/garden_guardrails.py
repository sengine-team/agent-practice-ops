"""Level-3 guardrail build dispatch for ``agent-ops garden --escalate``."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, garden_docs, garden_docs_dispatch
from agent_ops.jsontypes import JsonObject as Obj

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_escalate import Entry
    from agent_ops.garden_host import ExecFn

_COOLDOWN_S = 7 * 86400.0
_ID_RE = re.compile(r"\b(?:d|dq|q)-\d{8}-\d{4}-[0-9a-f]+\b")
_AGENT_RE = re.compile(r"\bdispatched\s+(\S+)")


def _division_repo(div_name: str) -> str | None:
    found = divisions.find_division(div_name, divisions.load_divisions())
    if found is None:
        return None
    own = (found.name, f"{found.name}-ops")
    if match := next((r for r in found.repos if r.name in own), None):
        return str(match)
    if found.cwd is not None and (found.cwd / ".git").exists():
        return str(found.cwd)
    if any(f"{found.name}-ops".startswith(p) for p in found.repo_prefixes):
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


def _extract_id(out: str) -> str:
    if hit := _ID_RE.search(out):
        return hit.group(0)
    if agent := _AGENT_RE.search(out):
        return agent.group(1)
    return next((s for ln in out.splitlines() if (s := ln.strip())), "dispatched")


def _dispatch_guardrail(
    div: str, rows: Sequence[Entry], st: Obj, now: float, run: ExecFn
) -> list[Entry]:
    raw = st.get("guardrails")
    recent = (
        {
            k: float(v)
            for k, v in raw.items()
            if isinstance(v, (int, float))
            and not isinstance(v, bool)
            and now - float(v) < _COOLDOWN_S
        }
        if isinstance(raw, Obj)
        else {}
    )
    if not (eligible := [item for item in rows if item.key not in recent]):
        st["guardrails"] = recent
        return []
    if not (repo := _division_repo(div)):
        return eligible
    item = eligible[0]
    res = run(
        ["agent-ops", "dispatch", repo, _task_text(item), "--mode", "build"], None
    )
    if res.returncode != 0:
        return [item]
    recent[item.key] = now
    st["guardrails"] = recent
    body = (
        f"Dispatched {_extract_id(res.stdout)} for {item.text} ({item.passes} passes)."
    )
    title = f"Garden guardrail dispatched: {item.key}"
    _ = briefs.add_brief(briefs.BriefInput(div, title, body, "info", repo), now=now)
    return []


def dispatch_level3(
    div: str, rows: Sequence[Entry], st: Obj, now: float, run: ExecFn
) -> list[Entry]:
    """Dispatch level-3 doc-garden and guardrail workers; return entries needing fallback."""
    doc_rows = [item for item in rows if garden_docs.is_doc_finding(item.key)]
    other_rows = [item for item in rows if not garden_docs.is_doc_finding(item.key)]
    failed_docs = garden_docs_dispatch.dispatch_doc_garden(div, doc_rows, st, now, run)
    return [*failed_docs, *_dispatch_guardrail(div, other_rows, st, now, run)]
