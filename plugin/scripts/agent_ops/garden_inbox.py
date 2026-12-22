"""Detect unread inbox notices with missing local recipients."""

from __future__ import annotations

import json
from contextlib import suppress
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match, garden_loop_health, paths, runs, wake
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.garden_scan import GardenScope


from agent_ops.garden_worker_owners import closed_worker_owners as closed_worker_owners

_INBOX_S = 7200.0
_POINTER_S = 1800.0
# message_screen.SEND_LIMIT; this module reads the state file it writes.
_SEND_LIMIT = 3


class Notices:
    """Which recipient has been told about which unpushed repository."""

    def __init__(self, unpushed: Mapping[str, str | None]) -> None:
        self._path: Path = paths.state_dir() / "garden" / "unpushed-told"
        # Clones may share a row. A clean repository has none and starts over.
        self._rows: set[tuple[str | None, str]] = {
            (row, key) for key, row in unpushed.items()
        }
        clean = {key for row, key in self._rows if row is None}
        text = ""
        with suppress(FileNotFoundError):
            text = self._path.read_text(encoding="utf-8")
        # One "recipient<tab>repository" per line.
        self._told: set[str] = {
            line for line in text.splitlines() if line.partition("\t")[2] not in clean
        }
        self.record("", [])

    def untold(self, who: str, lines: Sequence[str]) -> list[str]:
        """The lines, without the unpushed rows ``who`` has already had."""
        new = {row for row, key in self._rows if f"{who}\t{key}" not in self._told}
        had = dict(self._rows).keys() - new
        return [x for x in lines if x not in had]

    def record(self, who: str, lines: Sequence[str]) -> None:
        """Remember that ``who`` has had these lines."""
        self._told |= {f"{who}\t{key}" for row, key in self._rows if row in lines}
        text = "".join(f"{line}\n" for line in sorted(self._told))
        divisions.atomic_write(self._path, text)


def _unacked(row: JsonObject, now: float) -> bool:
    ts = row.get("created")
    if row.get("delivered") is not None or isinstance(ts, bool):
        return False
    return isinstance(ts, (int, float)) and (now - ts) > _INBOX_S


def _only_garden_notices(inbox: Path) -> bool:
    unread = [
        row
        for row in divisions.read_json_list(inbox)
        if row.get("delivered") is None and row.get("done") is None
    ]
    return bool(unread) and all(
        wake.is_garden_escalation(row.get("id"), row.get("message")) for row in unread
    )


def _unconfirmed(mark: Path, now: float) -> bool | None:
    """Whether a typed pointer is due an alert; None when none was typed."""
    try:
        row: object = json.loads(
            mark.with_suffix(".typing").read_text(encoding="utf-8"),
            object_pairs_hook=JsonObject,
        )
        if not isinstance(row, JsonObject):
            return None
        sends = float(str(row.get("sends")))
        first = float(str(row.get("first")))
    except (OSError, ValueError):
        return None
    return sends >= _SEND_LIMIT or now - first > _POINTER_S


def _due(mark: Path, now: float) -> bool:
    """Whether ``mark`` has been owed long enough to report."""
    typed = _unconfirmed(mark, now)
    if typed is not None:
        return typed
    # An Oversee mark with nothing typed is held or switched off.
    if mark.suffix != ".pointer":
        return False
    try:
        return now - mark.stat().st_mtime > _POINTER_S
    except OSError:
        return False


def _backlog(state_dir: Path, queue: str, rows: list[JsonObject], now: float) -> int:
    """Count old unread rows, unless a pointer finding already covers them."""
    folder = state_dir / "handoffs/pointers"
    marks = (folder / f"{queue}{end}" for end in (".pointer", ".oversee-owed"))
    if any(m.exists() and _due(m, now) for m in marks):
        return 0
    return sum(_unacked(r, now) for r in rows)


def pointer_finding(
    mark: Path, divs: Mapping[str, divisions.Division], now: float
) -> str | None:
    if not _due(mark, now):
        return None
    try:
        target = mark.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    q, typed = mark.stem, _unconfirmed(mark, now)
    if _only_garden_notices(mark.parent.parent / "inbox" / f"{q}.json"):
        return None
    cands = (target, q, q.removeprefix("agent:"))
    desk = next((d for c in cands if c and (d := divisions.find_desk(c, divs))), None)
    tag = f"desk {divisions.agent_name(desk)}" if desk else "no desk"
    state = "stale pointer >30m" if typed is None else "undelivered pointer"
    return f"comms: {state} [{q}] target={target or '?'} ({tag})"


def scan_inboxes(
    state_dir: Path,
    now: float,
    obs: set[str],
    splits: set[str],
    owners: Mapping[str, str],
) -> list[str]:
    out: list[str] = []
    for p in sorted((state_dir / "handoffs/inbox").glob("*.json")):
        if p.name.endswith(".delivery.json"):
            continue
        rows = divisions.read_json_list(p)
        kept = [
            r
            for r in rows
            if r.get("done") is None
            and r.get("id") not in obs
            and not wake.is_garden_escalation(r.get("id"), r.get("message"))
        ]
        unread = sum(r.get("delivered") is None for r in kept)
        if unread and p.stem.startswith("agent:"):
            splits.add(p.stem)
        if unread and (owner := owners.get(p.stem)):
            reason = (
                "inbox for closed worker"
                if p.stem.startswith(("agent:", "dispatch:"))
                else "repo inbox outside configured division"
            )
            out.append(f"comms: unread {reason} [{owner}|{p.stem}] x{unread}")
        elif n := _backlog(state_dir, p.stem, kept, now):
            out.append(f"comms: unacked inbox >2h [{p.stem}] x{n}")
    return out


def worker_subjects(scope: GardenScope) -> dict[str, set[str]]:
    state = paths.state_dir()
    subjects = garden_loop_health.worker_inventory(
        state,
        divisions.dispatch_records(state / "dispatches"),
        (scope.cutoff, scope.now),
    )
    garden_loop_health.add_run_subjects(
        subjects,
        runs.all_runs(),
        (scope.cutoff, scope.now),
        lambda repo: divisions_match.resolve_division(repo, scope.loaded).name,
    )
    subjects[divisions.OVERSEE_DIVISION].update(subjects.pop("", set()))
    return subjects
