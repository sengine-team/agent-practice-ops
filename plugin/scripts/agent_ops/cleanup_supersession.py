"""Resolve dispatch supersession chains against records and merge holds."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from agent_ops import cleanup_abandon, cleanup_proofs
from agent_ops.cleanup_proofs import (
    AbandonmentProof as AbandonmentProof,
)
from agent_ops.cleanup_proofs import (
    CleanupProofs as CleanupProofs,
)
from agent_ops.cleanup_proofs import (
    SupersessionProof as SupersessionProof,
)
from agent_ops.cleanup_recheck import holds_still_allow as holds_still_allow

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops import dispatch_worktree, merge_holds
    from agent_ops.cleanup_proofs import BoundRecord, SupEdge

type _DWT = dispatch_worktree.DispatchWorktree


def _split_holds(
    holds: Sequence[merge_holds.Hold],
) -> tuple[
    set[str],
    list[tuple[str, str]],
    dict[str, list[SupEdge]],
    dict[str, set[str]],
    frozenset[str],
]:
    non_sup: set[str] = set()
    sup_holds: list[tuple[str, str]] = []
    hold_edges: dict[str, list[SupEdge]] = {}
    sup_hold_ids: dict[str, set[str]] = {}
    all_open: set[str] = set()
    for hold in (h for h in holds if h.released is None):
        all_open.add(hold.key)
        if info := cleanup_proofs.superseded_hold_info(hold):
            rep, tip, ts = info
            old_id = hold.key.removeprefix(cleanup_proofs.DISPATCH_BRANCH)
            hold_edges.setdefault(old_id, []).append(
                cleanup_proofs.SupEdge(rep, None, tip, ts, hold.id)
            )
            sup_hold_ids.setdefault(old_id, set()).add(hold.id)
            sup_holds.append((hold.key, old_id))
        else:
            non_sup.add(hold.key)
    return non_sup, sup_holds, hold_edges, sup_hold_ids, frozenset(all_open)


def _repo_ok(
    did: str,
    repo: Path,
    by_id: Mapping[str, BoundRecord],
    scan_repos: Mapping[str, Path],
) -> bool:
    rec, scanned = by_id.get(did), scan_repos.get(did)
    return (rec is None or rec.repo == repo) and (scanned is None or scanned == repo)


def _find_merged_replacement(
    src: BoundRecord,
    first: SupEdge,
    edge_map: Mapping[str, tuple[SupEdge, ...]],
    ctx: tuple[Mapping[str, BoundRecord], Mapping[str, Path], float],
) -> str:
    by_id, scan_repos, now = ctx
    seen, stack = {src.dispatch_id}, [(first.target, first.ts)]
    while stack:
        cur, prev_ts = stack.pop()
        if cur in seen or not _repo_ok(cur, src.repo, by_id, scan_repos):
            continue
        seen.add(cur)
        rec = by_id.get(cur)
        if rec is not None and rec.created_at < src.created_at:
            continue
        if rec is not None and rec.status == "merged":
            return cur
        stack.extend(
            (nxt.target, nxt.ts)
            for nxt in edge_map.get(cur, ())
            if nxt.repo in (None, src.repo) and prev_ts <= nxt.ts <= now
        )
    return ""


def _prove_one(
    old_id: str,
    edge_map: Mapping[str, tuple[SupEdge, ...]],
    by_id: Mapping[str, BoundRecord],
    scan_repos: Mapping[str, Path],
    now: float,
) -> SupersessionProof | None:
    src = by_id.get(old_id)
    if src is None or not _repo_ok(old_id, src.repo, by_id, scan_repos):
        return None
    matches: list[tuple[str, float, str, str]] = []
    for edge in edge_map.get(old_id, ()):
        if not (
            edge.tip
            and edge.repo in (None, src.repo)
            and src.created_at <= edge.ts <= now
        ):
            continue
        if rep := _find_merged_replacement(
            src, edge, edge_map, (by_id, scan_repos, now)
        ):
            matches.append((edge.tip, edge.ts, rep, edge.hold_id))
    if len({tip for tip, _, _, _ in matches}) != 1:
        return None
    best_tip, best_ts, best_rep, _ = min(matches, key=lambda item: item[1])
    h_ids = frozenset(hid for _, _, _, hid in matches if hid)
    return SupersessionProof(
        old_id, src.repo, src.worktree, src.branch, best_tip, best_ts, best_rep, h_ids
    )


def resolve_cleanup_proofs(
    holds: Sequence[merge_holds.Hold],
    records: Sequence[_DWT],
    state: Path,
    now: float,
) -> CleanupProofs:
    """Resolve blocking merge holds and verified supersession/abandonment proofs."""
    by_id = cleanup_proofs.index_records(records)
    scan = cleanup_abandon.scan_dispatch_files(state)
    non_sup, sup_holds, hold_edges, sup_hold_ids, all_open = _split_holds(holds)
    merged_edges: dict[str, list[SupEdge]] = {k: list(v) for k, v in scan.edges.items()}
    for old_id, h_list in hold_edges.items():
        merged_edges.setdefault(old_id, []).extend(h_list)
    edge_map = {k: tuple(v) for k, v in merged_edges.items()}
    superseded: dict[str, SupersessionProof] = {}
    if math.isfinite(now):
        for old_id in edge_map:
            if {old_id, f"{cleanup_proofs.DISPATCH_BRANCH}{old_id}"} & non_sup:
                continue
            proof = _prove_one(old_id, edge_map, by_id, scan.repos, now)
            if proof is not None and sup_hold_ids.get(old_id, set()) <= proof.hold_ids:
                superseded[old_id] = proof
    held = non_sup | {key for key, old_id in sup_holds if old_id not in superseded}
    abandoned = (
        cleanup_abandon.resolve_abandoned(scan.abandoned, by_id, all_open, now)
        if math.isfinite(now)
        else {}
    )
    return CleanupProofs(frozenset(held), superseded, abandoned)
