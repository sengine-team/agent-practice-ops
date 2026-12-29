"""Remote dispatch records on this machine: relay their briefs and return their branch."""

from __future__ import annotations

import re
import time
from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, merge_holds

if TYPE_CHECKING:
    from pathlib import Path

from agent_ops.offload_return_store import RemoteDispatch as RemoteDispatch
from agent_ops.offload_return_store import decode as _decode
from agent_ops.offload_return_store import load as load
from agent_ops.offload_return_store import store as _store

_BRIEF_ID = re.compile(r"\bb-\d{8}-\d{4}-[0-9a-f]{4}\b")
type _Quad = tuple[str, str, str, str]


def _retired_dispatches(state_dir: Path | None) -> set[str] | None:
    try:
        holds = merge_holds.load_holds(state_dir)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return None
    return {
        hold.key
        for hold in holds
        if hold.released is None
        and (hold.reason == "cancelled" or hold.reason.startswith("superseded by d-"))
    }


def collectable(
    state_dir: Path | None, dispatch_id: str, paused: frozenset[str]
) -> list[RemoteDispatch]:
    retired = _retired_dispatches(state_dir)
    if retired is None:
        return []
    rows = [
        rec
        for rec in load(state_dir)
        if rec.division not in paused
        and rec.dispatch_id not in retired
        and not merge_holds.fenced(rec.dispatch_id)
    ]
    if dispatch_id:
        return [
            r for r in rows if r.dispatch_id == dispatch_id and r.status != "returned"
        ]
    return [r for r in rows if r.status == "active"]


def remember(rec: RemoteDispatch, state_dir: Path | None = None) -> None:
    """Atomically insert or replace ``rec`` by dispatch ID."""
    merge_holds.require_pickup(rec.dispatch_id)
    target = _store(state_dir)
    with divisions.file_lock(target):
        kept: list[dict[str, object]] = [
            dict(row)
            for row in divisions.read_json_list_strict(target)
            if (old := _decode(row)) is None or old.dispatch_id != rec.dispatch_id
        ]
        divisions.write_json_list(target, [*kept, asdict(rec)])


def remote_note(rec: RemoteDispatch, task: str) -> str:
    """Tell a remote worker what stays on this machine and how its work comes back."""
    branch = f"dispatch/{rec.dispatch_id}"
    build = rec.mode in {"build", "release"}
    steps = (
        f" For the gate run `just ci` (or repo tests), commit cleanly on `{branch}`, file any"
        " `decision` briefs before the final `info` gate brief, title that brief"
        " `gate: pass ...` and include `commit: <full SHA>` of the branch tip"
        " (no other brief merges), and file a `blocker` brief titled"
        " `gate: fail ...` if verification fails. An open `decision` or `blocker`"
        " brief for the run holds the merge until the lead resolves it."
        if build
        else ""
    )
    back = f" and, after your `info` gate brief, fetches `{branch}` and merges it"
    back = back if build else ""
    return (
        f" This worker runs on offload host {rec.host} in {rec.remote_path}, not on the"
        f" dispatching machine.{steps} Do not push and do not SSH back. Report only"
        " with `agent-ops brief add`: the dispatching machine pulls those briefs over"
        f" its own SSH master{back}. Never use `agent-ops message` or"
        " `agent-ops handoff add` toward the dispatching machine; nothing sent that"
        " way reaches it. Put any question in a `decision` brief and wait: the lead"
        " answers by typing into this pane. The dispatching machine's checkouts,"
        " plans, briefs and handoffs are not reachable from here."
        f"{_quoted_briefs(task)}"
    )


def _quoted_briefs(task: str) -> str:
    wanted = dict.fromkeys(_BRIEF_ID.findall(task))
    if not wanted:
        return ""
    all_b = briefs.list_briefs(include_resolved=True)
    found = {b.id: b for b in all_b if b.id in wanted}
    quoted = [
        f" {k} [{b.severity}] {b.title}: {b.summary[:1500]}"
        for k in wanted
        if (b := found.get(k))
    ]
    return " Briefs the task names, copied here:" + ";".join(quoted) if quoted else ""


def record_prompt_blocker(division: str, repo: str, did: str, err: str) -> None:
    """File a blocker brief when copying a remote dispatch prompt fails."""
    title = f"Offload prompt copy failed for {did}"
    body = f"{err} Worker was not started."
    _ = briefs.add_brief(briefs.BriefInput(division, title, body, "blocker", repo, did))


def record_undelivered(division: str, repo: str, did: str, why: str) -> None:
    """File a blocker for a launch whose brief is not confirmed delivered.

    It names no run, so ``_completion`` cannot take it for the worker's result.
    """
    title = f"Dispatch brief not confirmed delivered for {did}"
    _ = briefs.add_brief(briefs.BriefInput(division, title, why, "blocker", repo))


def track_launch(
    ids: _Quad,
    where: _Quad,
    task: str,
    *,
    record_as: str = "active",
    plan: tuple[str, str, str] = ("", "", ""),
) -> str:
    """Track a remote launch so its work returns, and return the worker's note.

    ``plan`` is ``(scope, design, base_commit)``. ``record_as`` is the stored
    status, or empty to store nothing.
    """
    rec = RemoteDispatch(
        *ids,
        *where,
        base_commit=plan[2],
        created_at=time.time(),
        scope=plan[0],
        design=plan[1],
        status=record_as,
    )
    if record_as:
        remember(rec)
    return remote_note(rec, task)
