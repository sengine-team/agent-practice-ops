"""Resolve dispatch supersession chains against merged records and merge holds."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_prune, dispatch_worktree, merge_holds
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner

type _DWT = dispatch_worktree.DispatchWorktree
type AutoReapCheck = Callable[[_DWT | None, str, Mapping[str, str]], bool]
type CwdFilter = Callable[[_DWT | None, str, tuple[str, ...]], tuple[str, ...]]

_SUPERSEDED_BY_RE = re.compile(r"superseded\s+by\s+([A-Za-z0-9_.-]+)", re.IGNORECASE)
_DISPATCH_BRANCH = "dispatch/"


def _str_val(row: JsonObject, key: str) -> str:
    val = row.get(key)
    return val.strip() if isinstance(val, str) else ""


def _superseded_replacer(hold: merge_holds.Hold) -> str:
    if hold.authority != "lead":
        return ""
    match = _SUPERSEDED_BY_RE.fullmatch(hold.reason.strip())
    return match.group(1) if match is not None else ""


def _scan_dispatch_files(
    state: Path, merged: set[str], sup_map: dict[str, set[str]]
) -> None:
    folder = state / "dispatches"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            row = loads_object(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        if row is None or not (did := _str_val(row, "dispatch_id")):
            continue
        if _str_val(row, "status") == "merged":
            merged.add(did)
        if rep := _str_val(row, "superseded_by"):
            sup_map.setdefault(did, set()).add(rep)
        if old := _str_val(row, "supersedes"):
            sup_map.setdefault(old, set()).add(did)


def _split_holds(
    holds: Sequence[merge_holds.Hold], sup_map: dict[str, set[str]]
) -> tuple[set[str], list[tuple[str, str]]]:
    non_sup: set[str] = set()
    sup_holds: list[tuple[str, str]] = []
    for hold in (h for h in holds if h.released is None):
        if rep := _superseded_replacer(hold):
            old_id = hold.key.removeprefix(_DISPATCH_BRANCH)
            sup_map.setdefault(old_id, set()).add(rep)
            sup_holds.append((hold.key, old_id))
        else:
            non_sup.add(hold.key)
    return non_sup, sup_holds


def _reaches_merged(
    start: str,
    sup_map: Mapping[str, set[str]],
    merged: frozenset[str],
    created: Mapping[str, float],
) -> bool:
    origin, seen, stack = created.get(start), {start}, list(sup_map.get(start, ()))
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        cur_ts = created.get(cur)
        if cur in merged and (origin is None or cur_ts is None or cur_ts >= origin):
            return True
        stack.extend(sup_map.get(cur, ()))
    return False


def resolve_holds_and_supersessions(
    holds: Sequence[merge_holds.Hold],
    records: Sequence[dispatch_worktree.DispatchWorktree],
    state: Path,
) -> tuple[frozenset[str], frozenset[str]]:
    """Split blocking merge holds from dispatches superseded by a later merged dispatch."""
    merged = {r.dispatch_id for r in records if r.status == "merged"}
    created = {r.dispatch_id: r.created_at for r in records}
    sup_map: dict[str, set[str]] = {}
    _scan_dispatch_files(state, merged, sup_map)
    non_sup, sup_holds = _split_holds(holds, sup_map)
    merged_set = frozenset(merged)
    sup_merged = frozenset(
        old
        for old in sup_map
        if not ({old, f"{_DISPATCH_BRANCH}{old}"} & non_sup)
        and _reaches_merged(old, sup_map, merged_set, created)
    )
    held = non_sup | {key for key, old_id in sup_holds if old_id not in sup_merged}
    return frozenset(held), sup_merged


def _never_reap(
    _rec: dispatch_worktree.DispatchWorktree | None,
    _did: str,
    _waiting: Mapping[str, str],
) -> bool:
    return False


def auto_reap_checker(
    state: Path, git: Runner, *, disabled: bool = False
) -> tuple[CwdFilter, AutoReapCheck]:
    """Build per-sweep cwd filter and auto-reap predicate for ``agent-ops clean``."""
    no_filter: CwdFilter = partial(cleanup_prune.filter_superseded_cwds, frozenset())
    if disabled:
        return no_filter, _never_reap
    try:
        holds = merge_holds.load_holds(state)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return no_filter, _never_reap
    held, sup = resolve_holds_and_supersessions(
        holds, dispatch_worktree.load_worktrees(state), state
    )

    def check(
        rec: _DWT | None,
        did: str,
        waiting: Mapping[str, str],
    ) -> bool:
        eff = rec.dispatch_id if rec else did
        blocked = not eff or eff in held or (rec is not None and rec.branch in held)
        if blocked:
            return False
        if eff in sup:
            return True
        return (
            rec is not None
            and eff not in waiting
            and cleanup_prune.is_clean_patch_landed(
                git, Path(rec.repo), Path(rec.worktree), rec.branch
            )
        )

    return partial(cleanup_prune.filter_superseded_cwds, sup), check
