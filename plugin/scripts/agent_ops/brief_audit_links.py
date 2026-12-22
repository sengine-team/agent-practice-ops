"""Group by source references and show evidence without closing work by inference."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

from agent_ops import consolidate_keys
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.brief_records import Brief, WorkEvidence

_REF = re.compile(r"(?<![\w-])[bdh]-\d{8}-\d{4}-[0-9a-f]{4}(?![\w-])")


def _reference(item: Brief) -> str:
    text = f"{item.title} {item.summary}"
    ready = re.search(r"ready-work:[\w-]+:[0-9a-f]+", text)
    if key := item.handoff_id or item.run_id or (ready.group(0) if ready else ""):
        return key
    refs = set(_REF.findall(text))
    return refs.pop() if len(refs) == 1 else ""


def related(items: list[Brief]) -> dict[str, list[str]]:
    groups: dict[str, set[str]] = defaultdict(set)
    active = {item.id: item for item in items if item.resolved is None}
    for item in active.values():
        if cause := consolidate_keys.brief_key(item):
            groups[f"{cause.rule}/{cause.digest}"].add(item.id)
        if key := _reference(item):
            groups[key].add(item.id)
            if key in active:
                groups[key].add(key)
    return {k: sorted(v) for k, v in sorted(groups.items()) if len(v) > 1}


def _same_repo(repo: str, source: object) -> bool:
    return not repo or repo in (source, str(source).rsplit("/", 1)[-1])


def matches(
    items: list[Brief],
    evidence: WorkEvidence,
    proofs: Mapping[str, JsonObject],
    dispatches: list[JsonObject],
    pending: list[JsonObject],
) -> JsonObject:
    index: dict[str, list[Brief]] = defaultdict(list)
    goals = {str(r.get("dispatch_id")): str(r.get("goal", "")) for r in dispatches}
    for item in items:
        proof = proofs.get(item.id)
        if proof and proof["ancestry"] == "on master":
            text = f"{item.title} {item.summary} {goals.get(item.run_id, '')}"
            for key in {item.id, item.run_id, *_REF.findall(text)}:
                index[key].append(item)

    def compare(
        key: str, title: str, created: float, refs: set[str], repo: str
    ) -> JsonObject:
        identifiers = refs | {key}
        held = bool(identifiers & evidence.protected)
        later = {
            b.id
            for ref in identifiers - {""}
            for b in index.get(ref, ())
            if b.created > created and _same_repo(repo, proofs[b.id]["repo"])
        }
        return JsonObject(id=key, title=title, held=held, later_receipts=sorted(later))

    failures = [
        compare(b.id, b.title, b.created, {b.run_id}, b.repo)
        for b in items
        if b.severity == "blocker"
        and b.title.lower().startswith("gate: fail")
        and evidence.classify(b) == "open"
    ]
    handoffs: list[JsonObject] = []
    for row in pending:
        refs = set(_REF.findall(f"{row.get('title', '')} {row.get('message', '')}"))
        runs = row.get("runs")
        if is_list(runs):
            refs.update(r for r in runs if isinstance(r, str))
        handoffs.append(
            compare(
                str(row["id"]),
                str(row.get("title", "")),
                float(str(row.get("created", 0))),
                refs,
                str(row.get("repo") or ""),
            )
        )
    return JsonObject(failed_gates=failures, handoffs=handoffs, groups=related(items))
