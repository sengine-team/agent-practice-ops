"""Audit one division's brief ledger. Only verified history changes are writable."""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from typing import TYPE_CHECKING

from agent_ops import brief_audit_cache, brief_audit_links, briefs, divisions
from agent_ops import brief_audit_store as store
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse
    from pathlib import Path


def report(root: Path, division: str) -> JsonObject:
    path = store.source(root, division)
    cache = brief_audit_cache.Preview(path)
    if previous := cache.reuse():
        return previous
    rows = store.read(path)
    evidence = briefs.work_evidence(root)
    matches = briefs.merged_dispatches(root)
    proofs = store.inspect_rows(rows, evidence, matches, preview_cache=cache.git)
    edits = store.changes(rows, proofs)
    items = [b for row in rows.values() if (b := briefs.brief_from_json(row))]
    pending = [
        r
        for r in divisions.read_json_list(root / "handoffs" / f"{division}.json")
        if (division, str(r.get("id"))) in evidence.handoffs
        and briefs.pending_handoff(r)
        and r.get("division") == division
    ]
    links = brief_audit_links.matches(
        items,
        evidence,
        proofs,
        divisions.read_json_list(root / "dispatch-worktrees.json"),
        pending,
    )
    totals = Counter(evidence.classify(item) for item in items)
    result = JsonObject(
        links,
        division=division,
        counts=totals,
        open_work=totals["open"] + len({str(row["id"]) for row in pending}),
        incomplete=evidence.incomplete,
        receipts=proofs,
        eligible=sorted(edits),
        apply=store.digest(edits) if edits else None,
    )
    cache.save(result)
    return result


def command(args: argparse.Namespace) -> int:
    root = divisions.state_path()
    try:
        if args.apply or args.undo:
            if denied := divisions.require_orchestrator(os.environ):
                raise ValueError(denied)
            if args.apply:
                result = JsonObject(undo=store.apply(root, args.division, args.apply))
            else:
                result = JsonObject(restored=store.undo(root, args.division, args.undo))
        else:
            result = report(root, args.division)
        print(json.dumps(result, sort_keys=True))
    except (ValueError, KeyError, OSError) as exc:
        print(f"brief audit failed: {exc}", file=sys.stderr)
        return 1
    return 0
