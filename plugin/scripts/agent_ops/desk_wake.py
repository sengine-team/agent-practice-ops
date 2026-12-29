from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    division_pause,
    divisions,
    divisions_hierarchy,
    oversee,
    quota_select,
    rotation_stop,
)
from agent_ops.commands import make_runner
from agent_ops.desk_idle import Herdr
from agent_ops.oversee_target import OverseeError
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.herdr_launch import PermSpec
    from agent_ops.jsontypes import JsonObject
    from agent_ops.rotate_policy import Leader

from agent_ops.desk_marker_process import marker_identity as marker_identity
from agent_ops.desk_marker_process import pane_process as pane_process
from agent_ops.desk_marker_process import pane_tab as pane_tab
from agent_ops.desk_marker_process import record_activity as record_activity
from agent_ops.desk_marker_process import result as result
from agent_ops.desk_marker_process import rows as rows
from agent_ops.desk_marker_process import server as server
from agent_ops.desk_marker_process import ticks as ticks
from agent_ops.desk_sleep_receipt import desk_lines as desk_lines
from agent_ops.desk_sleep_receipt import desk_state as desk_state
from agent_ops.desk_sleep_receipt import marker_state as marker_state
from agent_ops.desk_sleep_receipt import number as _number
from agent_ops.desk_sleep_receipt import slept_record as slept_record
from agent_ops.desk_sleep_receipt import state_file as state_file
from agent_ops.desk_sleep_receipt import validate as validate
from agent_ops.desk_wake_confirmation import confirm_leader as _confirm_leader
from agent_ops.desk_wake_confirmation import event_seen as _event_seen

type Ensure = Callable[..., oversee.OverseeResult]


@dataclass(frozen=True)
class WakeStart:
    div: divisions.Division
    run: Runner
    configured: Mapping[str, divisions.Division]
    perms: str | PermSpec | None
    rec: JsonObject
    ws: str


def record_sleep(agent: str, fields: Mapping[str, object]) -> None:
    divisions.atomic_write(state_file(agent), json.dumps(dict(fields), indent=1))


def dispatch_id_from_key(key: str) -> str:
    parts = key.split(":", 2)
    return parts[1] if len(parts) == 3 and parts[0] == "dispatch-integrate" else ""


def load_notice_state(path: Path) -> dict[str, str]:
    return {
        k: v
        for r in divisions.read_json_list_strict(path)
        if isinstance(k := r.get("id"), str) and isinstance(v := r.get("state"), str)
    }


def write_notice_state(path: Path, seen: Mapping[str, str]) -> None:
    divisions.write_json_list(
        path, [{"id": k, "state": v} for k, v in sorted(seen.items())]
    )


def is_own_lead(target: str, env: Mapping[str, str]) -> bool:
    return divisions_hierarchy.own_lead_filing(target, env)


def wake_division(
    target: str,
    reason: str,
    *,
    runner: Runner | None = None,
    configured: Mapping[str, divisions.Division] | None = None,
    start: tuple[Ensure, str | PermSpec | None] = (oversee.ensure_oversee, None),
) -> str:
    loaded = divisions.load_divisions() if configured is None else configured
    div = divisions.find_desk(target, loaded)
    if div is None:
        return "skipped"
    run = make_runner("herdr") if runner is None else runner
    try:
        with divisions.file_lock(
            rotation_stop.leader_lock_path(divisions.agent_name(div))
        ):
            outcome = _wake_locked(div, reason, run, loaded, start[1])
        if outcome.startswith("fallback:"):
            return _ensure_fallback(
                (div, loaded), run, start, reason, outcome.removeprefix("fallback:")
            )
        return outcome
    except (
        OverseeError,
        quota_select.OverrideError,
        divisions.StateReadError,
        OSError,
        ValueError,
    ) as exc:
        return f"failed: {exc}"


def _ensure_fallback(
    target: tuple[divisions.Division, Mapping[str, divisions.Division]],
    run: Runner,
    start: tuple[Ensure, str | PermSpec | None],
    reason: str,
    context: str,
) -> str:
    div, configured = target
    if div.name in division_pause.paused():
        if context == "needs-reconciliation":
            raise ValueError("desk needs reconciliation")
        return "stopped"
    ensure, perms = start
    opts = oversee.OverseeOptions(
        division=div.name,
        permissions=perms or oversee.OverseeOptions.permissions,
    )
    res = ensure(opts, runner=run, configured=configured)
    name = divisions.agent_name(div)
    state_file(name).unlink(missing_ok=True)
    log_event(
        "desk-wake",
        division=div.name,
        agent=name,
        reason=reason,
        action=res.action,
        fallback=context,
    )
    return "awake" if res.action == "exists" else "started"


def _wake_locked(
    div: divisions.Division,
    reason: str,
    run: Runner,
    configured: Mapping[str, divisions.Division],
    perms: str | PermSpec | None,
) -> str:
    snapshot = Herdr.read(run)
    context = _wake_context(snapshot, div, configured)
    if isinstance(context, str):
        if context in ("stopped", "needs-reconciliation"):
            if reason == "inbox":
                return f"fallback:{context}"
            if context == "needs-reconciliation":
                raise ValueError("desk needs reconciliation")
        return context
    desk, rec, phase = context
    ws = desk.ws_id
    present = validate(
        run, (div, ws), rec, absent_ok=phase in ("starting", "cleanup", "event")
    )
    if all((phase == "event", present)):
        raise ValueError("unexpected marker after cleanup")
    if phase == "sleeping" or (
        all(
            (
                phase == "starting",
                present,
                not desk.name,
                replacement := rec.get("replacement"),
            )
        )
        and isinstance(replacement, str)
        and not pane_tab(run, ws, replacement)
    ):
        _start_replacement(WakeStart(div, run, configured, perms, rec, ws), reason)
    _confirm_leader(run, div, rec)
    if rec.get("phase") == "starting":
        rec["phase"] = "cleanup"
        record_sleep(divisions.agent_name(div), rec)
    _close_marker(run, div, ws, rec)
    _confirm_leader(run, div, rec)
    rec["phase"] = "event"
    name = divisions.agent_name(div)
    record_sleep(name, rec)
    _record_wake_event(div, reason, rec, name)
    state_file(name).unlink()
    return "started"


def _wake_context(
    snapshot: Herdr,
    div: divisions.Division,
    configured: Mapping[str, divisions.Division],
) -> tuple[Leader, JsonObject, object] | str:
    if not snapshot.workspaces:
        return "failed: herdr unavailable"
    desk = snapshot.leader(div, configured)
    if desk is None:
        return "stopped"
    rec = slept_record(divisions.agent_name(div))
    phase = rec.get("phase")
    if all((desk.name, phase not in ("creating", "starting", "cleanup", "event"))):
        return "awake"
    valid_phases = ("sleeping", "starting", "cleanup", "event")
    if not all(
        (desk.ws_label == divisions.workspace_label(div), phase in valid_phases)
    ):
        return "needs-reconciliation"
    return desk, rec, phase


def _start_replacement(start: WakeStart, reason: str) -> None:
    start.rec.update(phase="creating", reason=reason, began=time.time())
    record_sleep(divisions.agent_name(start.div), start.rec)

    def reserve(pane: str) -> None:
        tab = pane_tab(start.run, start.ws, pane)
        if not tab or pane == start.rec["pane"]:
            raise ValueError("unexpected replacement")
        start.rec.update(phase="starting", replacement=pane, replacement_tab=tab)
        record_sleep(divisions.agent_name(start.div), start.rec)

    oversee.start_owned_desk(
        (start.div, start.configured),
        start.ws,
        start.run,
        start.perms or oversee.OverseeOptions.permissions,
        reserve,
    )


def _close_marker(
    run: Runner, div: divisions.Division, ws: str, rec: JsonObject
) -> None:
    if not validate(run, (div, ws), rec, absent_ok=True):
        return
    if rec["phase"] != "cleanup":
        raise ValueError("unexpected marker after cleanup")
    _ = run(["pane", "close", str(rec["pane"])])
    if validate(run, (div, ws), rec, absent_ok=True):
        raise ValueError("marker close failed")


def _record_wake_event(
    div: divisions.Division, reason: str, rec: JsonObject, name: str
) -> None:
    token = str(rec["transition"])
    if not _event_seen(token):
        log_event(
            "desk-wake",
            division=div.name,
            agent=name,
            reason=rec.get("reason"),
            transition=token,
            action="started",
            latency_s=time.time() - _number(rec, "began"),
            rss_kib=_number(rec, "rss_kib"),
            slept_s=time.time() - _number(rec, "slept_at"),
        )
    if not _event_seen(token):
        raise ValueError("wake event unconfirmed")
