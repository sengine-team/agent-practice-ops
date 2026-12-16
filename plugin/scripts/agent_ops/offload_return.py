"""Remote dispatch records on this machine: relay their briefs and return their branch."""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, merge_holds
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from pathlib import Path

_STORE = "offload-returns.json"
_BRIEF_ID = re.compile(r"\bb-\d{8}-\d{4}-[0-9a-f]{4}\b")
type _Quad = tuple[str, str, str, str]


@dataclass(frozen=True)
class RemoteDispatch:
    """One dispatch that runs on an offload host, as this machine tracks it."""

    dispatch_id: str
    division: str
    repo: str
    mode: str
    host: str
    ssh_host: str
    remote_path: str
    agent: str = ""
    base_commit: str = ""
    created_at: float = 0.0
    relayed: tuple[str, ...] = ()
    status: str = "active"
    detail: str = ""


def _store(state_dir: Path | None) -> Path:
    return (divisions.state_path() if state_dir is None else state_dir) / _STORE


def _decode(row: JsonObject) -> RemoteDispatch | None:
    keys = ("dispatch_id", "division", "repo", "mode", "host", "ssh_host")
    texts = [row.get(k) for k in (*keys, "remote_path", "agent", "base_commit")]
    texts += [row.get("status", "active"), row.get("detail", "")]
    created, relayed = row.get("created_at", 0.0), row.get("relayed", [])
    if isinstance(created, bool) or not isinstance(created, int | float):
        return None
    if not is_list(relayed) or not all(isinstance(t, str) for t in texts):
        return None
    did, div, repo, mode, host, ssh, path, agent, base, status, detail = map(str, texts)
    ids = tuple(i for i in relayed if isinstance(i, str))
    rec = RemoteDispatch(did, div, repo, mode, host, ssh, path, agent, base)
    return replace(
        rec, created_at=float(created), relayed=ids, status=status, detail=detail
    )


def load(state_dir: Path | None = None) -> list[RemoteDispatch]:
    """Return every tracked remote dispatch."""
    rows = divisions.read_json_list(_store(state_dir))
    return [rec for row in rows if (rec := _decode(row)) is not None]


def _retired_dispatches(state_dir: Path | None) -> set[str]:
    try:
        holds = merge_holds.load_holds(state_dir)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return set()
    return {
        hold.key
        for hold in holds
        if hold.released is None
        and (hold.reason == "cancelled" or hold.reason.startswith("superseded by d-"))
    }


def collectable(
    state_dir: Path | None, dispatch_id: str, paused: frozenset[str]
) -> list[RemoteDispatch]:
    rows = [rec for rec in load(state_dir) if rec.division not in paused]
    if dispatch_id:
        return [
            r for r in rows if r.dispatch_id == dispatch_id and r.status != "returned"
        ]
    retired = _retired_dispatches(state_dir)
    return [r for r in rows if r.status == "active" and r.dispatch_id not in retired]


def remember(rec: RemoteDispatch, state_dir: Path | None = None) -> None:
    """Atomically insert or replace ``rec`` by dispatch ID."""
    target = _store(state_dir)
    with divisions.file_lock(target):
        kept = [
            asdict(old)
            for row in divisions.read_json_list(target)
            if (old := _decode(row)) is not None and old.dispatch_id != rec.dispatch_id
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


def track_launch(ids: _Quad, where: _Quad, task: str, *, save: bool = True) -> str:
    """Track a remote launch so its work returns, and return the worker's note."""
    rec = RemoteDispatch(*ids, *where, created_at=time.time())
    if save:
        remember(rec)
    return remote_note(rec, task)
