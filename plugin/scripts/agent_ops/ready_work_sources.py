"""Ready work sources."""

from __future__ import annotations

from dataclasses import dataclass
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


def _dependencies(root: Path, division: str) -> tuple[set[str], dict[str, float]]:
    path = root / "handoffs" / f"{division}.json"
    active: set[str] = set()
    retired: dict[str, float] = {}
    for row in divisions.read_json_list(path):
        hid = row.get("id")
        if not hid or row.get("division") != division or row.get("inbox"):
            continue
        key = str(hid)
        done = row.get("done")
        if done is None and not row.get("merged_into"):
            active.add(key)
        elif isinstance(done, (int, float)):
            retired[key] = max(retired.get(key, 0.0), float(done))
    return active, retired


@dataclass(frozen=True)
class ReadySources:
    active: dict[str, set[str]]
    handoffs: set[str]
    retired: dict[str, dict[str, float]]


def _worker_done(records: list[briefs.Brief]) -> dict[str, float]:
    done: dict[str, float] = {}
    for b in records:
        if b.severity in ("info", "blocker") and b.run_id:
            done[b.run_id] = max(done.get(b.run_id, 0.0), b.created)
    return done


def _resolved_by_severity(
    records: list[briefs.Brief], severity: str
) -> dict[str, float]:
    return {
        b.id: b.resolved
        for b in records
        if b.severity == severity and b.resolved is not None
    }


def collect_sources(
    records: list[briefs.Brief], reasons: set[str], root: Path, division: str
) -> ReadySources:
    sources: dict[str, set[str]] = {}
    retired: dict[str, dict[str, float]] = {}
    if "capacity" in reasons:
        sources["capacity"] = capacity_evidence(root, division)
    if "worker" in reasons:
        worker_done = _worker_done(records)
        sources["worker"] = isolated_dispatches(root, division) - set(worker_done)
        retired["worker"] = worker_done
    handoffs, retired_handoffs = (
        _dependencies(root, division) if "dependency" in reasons else (set[str](), {})
    )
    decisions = {
        b.id for b in records if b.resolved is None and b.severity == "decision"
    }
    blockers = {b.id for b in records if b.resolved is None and b.severity == "blocker"}
    res_decisions = _resolved_by_severity(records, "decision")
    res_blockers = _resolved_by_severity(records, "blocker")
    sources.update(authority=decisions, dependency=handoffs | decisions | blockers)
    retired["authority"] = res_decisions
    retired["dependency"] = {**retired_handoffs, **res_decisions, **res_blockers}
    return ReadySources(sources, handoffs, retired)
