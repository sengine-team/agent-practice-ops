"""Dispatch-file scanning and explicit >48h abandonment proof resolution."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import cleanup_proofs, cleanup_stale_dirty
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.cleanup_proofs import (
        AbandonmentProof,
        AbandonRaw,
        BoundRecord,
        ScanData,
        SupEdge,
    )


def _collect_row_edges(
    row: JsonObject, did: str, repo: Path, edges: dict[str, list[SupEdge]]
) -> None:
    ts = cleanup_proofs.finite_ts(row.get("superseded_at"))
    if ts is None:
        return
    tip = cleanup_proofs.norm_oid(cleanup_proofs.str_val(row, "superseded_tip"))
    if rep := cleanup_proofs.str_val(row, "superseded_by"):
        edges.setdefault(did, []).append(cleanup_proofs.SupEdge(rep, repo, tip, ts))
    if old := cleanup_proofs.str_val(row, "supersedes"):
        edges.setdefault(old, []).append(cleanup_proofs.SupEdge(did, repo, tip, ts))


def _parse_abandonment(row: JsonObject, did: str, repo: Path) -> AbandonRaw | None:
    if cleanup_proofs.str_val(row, "status") != "abandoned":
        return None
    ts = cleanup_proofs.finite_ts(row.get("abandoned_at"))
    tip = cleanup_proofs.norm_oid(cleanup_proofs.str_val(row, "abandoned_tip"))
    wt = cleanup_proofs.safe_resolve(cleanup_proofs.str_val(row, "worktree"))
    branch = cleanup_proofs.str_val(row, "branch")
    if ts is None or not tip or wt is None or not branch:
        return None
    return cleanup_proofs.AbandonRaw(did, repo, wt, branch, tip, ts)


def scan_dispatch_files(state: Path) -> ScanData:
    """Scan ``state/dispatches/*.json`` for repo-bound supersession and abandonment data."""
    folder = state / "dispatches"
    repos: dict[str, Path] = {}
    edges: dict[str, list[SupEdge]] = {}
    abandoned: list[AbandonRaw] = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            row = loads_object(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        did = cleanup_proofs.str_val(row, "dispatch_id") if row is not None else ""
        repo = (
            cleanup_proofs.safe_resolve(cleanup_proofs.str_val(row, "repo"))
            if row is not None and did
            else None
        )
        if row is None or not did or repo is None:
            continue
        repos[did] = repo
        _collect_row_edges(row, did, repo, edges)
        if cand := _parse_abandonment(row, did, repo):
            abandoned.append(cand)
    return cleanup_proofs.ScanData(
        repos, {k: tuple(v) for k, v in edges.items()}, tuple(abandoned)
    )


def resolve_abandoned(
    cands: Sequence[AbandonRaw],
    by_id: Mapping[str, BoundRecord],
    all_open_holds: frozenset[str],
    now: float,
) -> dict[str, AbandonmentProof]:
    """Validate explicit >48h abandonment candidates against records and open holds."""
    age_cutoff = now - cleanup_stale_dirty.ABANDONED_DIRTY_AGE_S
    out: dict[str, AbandonmentProof] = {}
    for cand in cands:
        src = by_id.get(cand.dispatch_id)
        if src is None or ({cand.dispatch_id, src.branch} & all_open_holds):
            continue
        scope_ok = (
            cand.repo == src.repo
            and cand.worktree == src.worktree
            and bool(cand.branch)
            and cand.branch == src.branch
        )
        age_ok = (
            src.created_at <= cand.abandoned_at <= now
            and cand.abandoned_at < age_cutoff
            and src.created_at < age_cutoff
        )
        if scope_ok and age_ok:
            out[cand.dispatch_id] = cleanup_proofs.AbandonmentProof(
                cand.dispatch_id,
                cand.repo,
                cand.worktree,
                cand.branch,
                cand.tip,
                cand.abandoned_at,
                src.created_at,
            )
    return out
