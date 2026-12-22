"""Ready work sources."""

from __future__ import annotations

from pathlib import Path

from agent_ops import briefs, divisions, offload_return
from agent_ops import dispatch_worktree_store as store
from agent_ops.dispatch_queue_rows import CorruptError, parse


def isolated_dispatches(root: Path, division: str) -> set[str]:
    local = {
        record.dispatch_id
        for record in store.load_worktrees(root)
        if record.status == "active"
        and record.division == division
        and Path(record.worktree).resolve() != Path(record.repo).resolve()
    }
    return local | {
        record.dispatch_id
        for record in offload_return.collectable(root, "", frozenset())
        if record.division == division
        and record.mode == "build"
        and Path(record.remote_path).is_absolute()
    }


def capacity_evidence(root: Path, division: str) -> set[str]:
    try:
        rows, _ = parse(root / "dispatch-queue.json")
    except CorruptError:
        return set()
    return {row.id for row in rows if row.division == division and row.id}


def _dependencies(root: Path, division: str) -> set[str]:
    path = root / "handoffs" / f"{division}.json"
    return {
        str(row["id"])
        for row in divisions.read_json_list(path)
        if row.get("id")
        and row.get("done") is None
        and row.get("division") == division
        and not (row.get("merged_into") or row.get("inbox"))
    }


def collect_sources(
    records: list[briefs.Brief], reasons: set[str], root: Path, division: str
) -> tuple[dict[str, set[str]], set[str]]:
    sources: dict[str, set[str]] = {}
    if "capacity" in reasons:
        sources["capacity"] = capacity_evidence(root, division)
    if "worker" in reasons:
        sources["worker"] = isolated_dispatches(root, division) - {
            b.run_id for b in records if b.severity in ("info", "blocker")
        }
    handoffs = _dependencies(root, division) if "dependency" in reasons else set[str]()
    open_rows = [b for b in records if b.resolved is None]
    decisions = {b.id for b in open_rows if b.severity == "decision"}
    blockers = {b.id for b in open_rows if b.severity == "blocker"}
    sources.update(authority=decisions, dependency=handoffs | decisions | blockers)
    return sources, handoffs
