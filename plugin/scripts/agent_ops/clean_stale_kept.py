"""Retry worktrees kept after their pane closed, and tell the lead once."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_archive,
    clean_stale_guard,
    clean_stale_save,
    cleanup_events,
    dispatch_worktree,
    divisions,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

    type Notify = Callable[[str, str, str], object]

_KEPT = "clean-stale-kept.json"
_DAMAGED = "clean-damaged-briefs.json"
_FALLBACK = "oversee"


@dataclass(frozen=True)
class Sweeper:
    """What a retry needs from the current sweep."""

    state_dir: Path
    git: Runner
    herdr: Runner
    now: float
    reapable: Callable[[DispatchWorktree], bool]
    notify: Notify


@dataclass(frozen=True)
class Kept:
    """One kept worktree: what was saved, where, and whether the lead was told."""

    dispatch: str
    ref: str
    saved: clean_archive.WorkState | None
    noticed: bool = False


def _text(row: JsonObject, key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _decode(row: JsonObject) -> Kept:
    keys = ("head_ref", "head", "tip", "tree", "status")
    values = [row.get(key) for key in keys]
    texts = [value for value in values if isinstance(value, str)]
    saved = clean_archive.WorkState(*texts) if len(texts) == len(keys) else None
    return Kept(
        _text(row, "dispatch"), _text(row, "ref"), saved, row.get("noticed") is True
    )


def _load(state_dir: Path) -> dict[str, Kept]:
    rows = divisions.read_json_list(state_dir / _KEPT)
    return {item.dispatch: item for item in map(_decode, rows) if item.dispatch}


def _store(state_dir: Path, dispatch: str, item: Kept | None) -> None:
    path = state_dir / _KEPT
    with divisions.file_lock(path):
        items = _load(state_dir)
        if item is None:
            _ = items.pop(dispatch, None)
        else:
            items[dispatch] = item
        rows = [
            {"dispatch": k.dispatch, "ref": k.ref, "noticed": k.noticed}
            | ({} if k.saved is None else asdict(k.saved))
            for k in items.values()
        ]
        divisions.write_json_list(path, rows)


def keep(
    state_dir: Path, rec: DispatchWorktree, item: Kept, *, why: str, notify: Notify
) -> None:
    """Remember a kept worktree for later sweeps, with one notice to its lead."""
    old = _load(state_dir).get(rec.dispatch_id)
    noticed = old is not None and old.noticed
    if not noticed:
        saved = f"Work saved at {item.ref}." if item.ref else "Nothing needed saving."
        body = (
            f"agent-ops clean closed the stale worker pane for {rec.dispatch_id} but "
            f"{why}. {saved} Repository: {rec.repo}. Later sweeps retry the removal."
        )
        key = f"clean-reap-kept:{rec.dispatch_id}"
        noticed = notify(rec.division or _FALLBACK, key, body) is not False
    _store(
        state_dir, rec.dispatch_id, Kept(item.dispatch, item.ref, item.saved, noticed)
    )


def _retry_one(sweep: Sweeper, rec: DispatchWorktree, item: Kept) -> str:
    """Save a changed tree again and wait a sweep; else try the guarded removal."""
    if item.saved is None or clean_archive.work_state(rec) != item.saved:
        found = clean_stale_save.save(sweep.git, rec, sweep.now)
        if found is None:
            return f"kept {rec.worktree}: could not archive it"
        _store(
            sweep.state_dir,
            rec.dispatch_id,
            Kept(item.dispatch, found.ref, found.state, item.noticed),
        )
        return f"kept {rec.worktree}: changed; saved again, will retry"
    evidence = clean_stale_guard.Evidence(
        sweep.state_dir,
        sweep.git,
        sweep.herdr,
        "",
        item.saved,
        lambda: sweep.reapable(rec),
    )
    if why := clean_stale_guard.remove(rec, evidence):
        return why
    _store(sweep.state_dir, rec.dispatch_id, None)
    if item.ref:
        body = (
            f"agent-ops clean removed {rec.worktree} for {rec.dispatch_id} on a retry. "
            f"Work saved at {item.ref} in {rec.repo}."
        )
        _ = sweep.notify(
            rec.division or _FALLBACK, f"clean-reap:{rec.dispatch_id}", body
        )
    return ""


def retry(sweep: Sweeper) -> list[str]:
    """Try every kept worktree again; return why each one is still kept."""
    records = {
        r.dispatch_id: r for r in dispatch_worktree.load_worktrees(sweep.state_dir)
    }
    errors: list[str] = []
    for dispatch, item in _load(sweep.state_dir).items():
        rec = records.get(dispatch)
        if rec is None or not Path(rec.worktree).is_dir():
            _store(sweep.state_dir, dispatch, None)
        elif why := _retry_one(sweep, rec, item):
            errors.append(f"{dispatch}: {why}")
            current = _load(sweep.state_dir).get(dispatch)
            if current is not None and not current.noticed:
                keep(sweep.state_dir, rec, current, why=why, notify=sweep.notify)
    return errors


def alert_damaged_briefs(state_dir: Path, notify: Notify) -> None:
    """Alert once for each damaged brief file, which stops worktree cleanup."""
    path = state_dir / _DAMAGED
    told = {_text(row, "path") for row in divisions.read_json_list(path)}
    now: set[str] = set()
    for damaged in cleanup_events.damaged_briefs(state_dir):
        name = str(damaged)
        if name not in told:
            body = (
                f"agent-ops clean cannot read the brief file {name} "
                f"(changed {damaged.stat().st_mtime_ns}). No worktree is removed on "
                "this machine until it is repaired."
            )
            if notify(_FALLBACK, f"briefs-damaged:{name}", body) is False:
                continue
        now.add(name)
    if now != told:
        with divisions.file_lock(path):
            divisions.write_json_list(path, [{"path": name} for name in sorted(now)])
