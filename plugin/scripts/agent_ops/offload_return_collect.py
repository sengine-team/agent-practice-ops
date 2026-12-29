"""Relay a remote dispatch's briefs here and return its branch when it finishes."""

from __future__ import annotations

import json
import shlex
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree_store import require_launch_state
from agent_ops.division_pause import paused as paused_divisions
from agent_ops.divisions import StateReadError
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.offload_return import RemoteDispatch, collectable, remember
from agent_ops.offload_return_git import PEER_SSH, gate_passed, return_branch

if TYPE_CHECKING:
    from agent_ops.commands import Runner

MAX_AGE_S = 3 * 86400
_DUMP = (
    "import json,os,sys\nfrom pathlib import Path\n"
    "x=os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state')\n"
    "d=Path(os.environ.get('AGENT_OPS_STATE_DIR') or Path(x,'agent-ops'),'briefs')\n"
    "out=[]\n"
    "for p in sorted(d.glob('*.json')) if d.is_dir() else ():\n"
    " try: rows=json.loads(p.read_text(encoding='utf-8'))\n"
    " except (OSError,ValueError): continue\n"
    " if isinstance(rows,list): out+=[r for r in rows if isinstance(r,dict) and r.get('run_id')==sys.argv[1]]\n"
    "print(json.dumps(out))\n"
)


def relay_briefs(
    rec: RemoteDispatch, ssh: Runner, state_dir: Path | None = None
) -> tuple[RemoteDispatch, str]:
    """File the remote worker's new briefs here; return the record and any error.

    ``ssh`` is ``peer-ssh`` by default: this machine pulls over its own master.
    """
    from agent_ops import merge_holds

    merge_holds.require_pickup(rec.dispatch_id)
    cmd = f"python3 -c {shlex.quote(_DUMP)} {shlex.quote(rec.dispatch_id)}"
    done = ssh((rec.ssh_host, cmd))
    rows = _json_list(done.stdout) if done.returncode == 0 else None
    if rows is None:
        why = done.stderr.strip().splitlines()[-1:] or ["unreadable brief list"]
        return rec, f"{rec.host} unreachable for {rec.dispatch_id}: {why[0]}"
    found = (briefs.brief_from_json(r) for r in rows if isinstance(r, JsonObject))
    remote = sorted((b for b in found if b is not None), key=lambda b: b.created)
    seen = list(rec.relayed)
    for item in (b for b in remote if b.id not in seen):
        seen.append(item.id)
        if item.is_worker_result:
            _ = briefs.add_brief(_relayed(rec, item), state_dir=state_dir)
            # Saved at once, so a later failure cannot file this brief again.
            remember(replace(rec, relayed=tuple(seen)), state_dir)
    return replace(rec, relayed=tuple(seen)), ""


def _json_list(text: str) -> list[object] | None:
    try:
        raw: object = json.loads(text, object_pairs_hook=JsonObject)
    except ValueError:
        return None
    return raw if is_list(raw) else None


def _relayed(rec: RemoteDispatch, item: briefs.Brief) -> briefs.BriefInput:
    return briefs.BriefInput(
        division=item.division or rec.division,
        title=item.title,
        summary=f"{item.summary} [relayed from {rec.host} brief {item.id}]",
        severity=item.severity,
        repo=item.repo or Path(rec.repo).name,
        run_id=rec.dispatch_id,
        work=item.work,
        handoff_id=item.handoff_id,
    )


def _completion(rec: RemoteDispatch, state_dir: Path | None) -> briefs.Brief | None:
    """Find the worker's final result; a build ends only on a gate pass or a blocker."""
    reports = briefs.list_briefs(include_resolved=True, state_dir=state_dir)
    gated = rec.mode in {"build", "release"}
    return next(
        (
            b
            for b in reports
            if b.run_id == rec.dispatch_id
            and b.is_worker_result
            and b.severity != "decision"
            and (not gated or b.severity == "blocker" or gate_passed(b))
        ),
        None,
    )


def collect(
    state_dir: Path | None = None,
    *,
    ssh: Runner | None = None,
    git: Runner | None = None,
    now: float | None = None,
    dispatch_id: str = "",
) -> list[str]:
    """Collect active dispatches, or explicitly return one dispatch including blockers."""
    run_ssh = make_runner(PEER_SSH, seconds=30.0) if ssh is None else ssh
    moment = time.time() if now is None else now
    lines: list[str] = []
    try:
        require_launch_state("", state_dir)
    except StateReadError as exc:
        briefs.report_unreadable(exc)
        return lines
    for rec in collectable(state_dir, dispatch_id, paused_divisions()):
        args = (rec, run_ssh, git, (state_dir, moment))
        try:
            briefs.require_readable(rec.division, state_dir)
            new, line = (
                _collect_one(*args, manual=True) if dispatch_id else _collect_one(*args)
            )
            if new != rec:
                remember(new, state_dir)
        except StateReadError as exc:
            briefs.report_unreadable(exc)
            continue
        if line:
            lines.append(line)
    return lines


def _collect_one(
    rec: RemoteDispatch,
    ssh: Runner,
    git: Runner | None,
    where: tuple[Path | None, float],
    *,
    manual: bool = False,
) -> tuple[RemoteDispatch, str]:
    from agent_ops import merge_holds

    merge_holds.require_pickup(rec.dispatch_id)
    state_dir, moment = where
    relayed, err = relay_briefs(rec, ssh, state_dir)
    report = _completion(relayed, state_dir)
    done = report.severity if report else ""
    if not manual and moment - rec.created_at > MAX_AGE_S and done != "info":
        msg = f"Remote dispatch {rec.dispatch_id} on {rec.host} expired unreturned."
        item = briefs.BriefInput(
            rec.division,
            f"Remote dispatch {rec.dispatch_id} expired unreturned",
            msg,
            "blocker",
            Path(rec.repo).name,
            rec.dispatch_id,
        )
        _ = briefs.add_brief(item, now=moment, state_dir=state_dir)
        return replace(relayed, status="closed", detail="expired"), msg
    if err or not done:
        return relayed, err
    closed = replace(relayed, status="closed", detail=f"worker filed {done}")
    if relayed.mode not in {"build", "release"}:
        return closed, ""
    if report is not None and report.severity == "blocker":
        if not manual:
            return closed, ""
        recovered, line = return_branch(closed, git, state_dir, ssh=ssh, report=report)
        return (
            recovered,
            f"Remote dispatch {rec.dispatch_id} reported a blocker ({report.id}): {report.title}. {line}",
        )
    return return_branch(relayed, git, state_dir, ssh=ssh, report=report)
