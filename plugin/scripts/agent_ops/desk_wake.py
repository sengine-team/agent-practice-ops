"""Start a sleeping division desk in its workspace, and say which desks sleep.

A desk sleeps when its workspace is open but its agent has ended. Waking runs the
normal ``ensure_oversee`` start, which writes ``prompts/ovr-<short>.md`` with the
Startup Snapshot and the prior handoff note, so the desk resumes where it stopped.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from agent_ops import divisions, oversee, quota_select
from agent_ops.commands import make_runner
from agent_ops.desk_idle import Herdr
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.oversee_target import OverseeError
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.herdr_launch import PermSpec

type Ensure = Callable[..., oversee.OverseeResult]


def state_file(agent: str) -> Path:
    """Return the record a sleeping desk leaves for its next wake."""
    return divisions.state_path() / "desks" / f"{agent}.json"


def record_sleep(agent: str, fields: Mapping[str, object]) -> None:
    divisions.atomic_write(state_file(agent), json.dumps(dict(fields), indent=1))


def slept_record(agent: str) -> JsonObject:
    try:
        found = loads_object(state_file(agent).read_text(encoding="utf-8"))
    except OSError:
        return JsonObject()
    return JsonObject() if found is None else found


def dispatch_id_from_key(key: str) -> str:
    parts = key.split(":", 2)
    return parts[1] if len(parts) == 3 and parts[0] == "dispatch-integrate" else ""


def load_notice_state(path: Path) -> dict[str, str]:
    return {
        k: v
        for r in divisions.read_json_list(path)
        if isinstance(k := r.get("id"), str) and isinstance(v := r.get("state"), str)
    }


def write_notice_state(path: Path, seen: Mapping[str, str]) -> None:
    divisions.write_json_list(
        path, [{"id": k, "state": v} for k, v in sorted(seen.items())]
    )


resolve = divisions.find_desk


def is_own_lead(target: str, env: Mapping[str, str]) -> bool:
    """Return whether the caller is the standing lead for the target division."""
    keys = ("AGENT_OPS_DISPATCH_ID", "AGENT_RUNS_UNIT", "AGENT_OPS_INTERACTIVE")
    raw = env.get("AGENT_OPS_DIVISION") or env.get("AGENT_RUNS_DIVISION") or ""
    if not raw.strip() or any(env.get(key) for key in keys):
        return False
    loaded = divisions.load_divisions()
    caller = divisions.find_division(raw, loaded)
    recipient = divisions.find_division(target, loaded)
    return (caller.name if caller else raw.strip()) == (
        recipient.name if recipient else target
    )


def _number(record: JsonObject, key: str) -> float:
    value = record.get(key)
    return float(value) if isinstance(value, (int, float)) else 0.0


def _start(
    div: divisions.Division,
    reason: str,
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    start: tuple[Ensure, str | PermSpec | None],
) -> str:
    agent, began = divisions.agent_name(div), time.time()
    ensure, perms = start
    opts = oversee.OverseeOptions(division=div.tag)
    if perms is not None:
        opts = oversee.OverseeOptions(division=div.tag, permissions=perms)
    try:
        result = ensure(opts, runner=runner, configured=configured)
    except (OverseeError, quota_select.OverrideError, OSError) as exc:
        log_event("desk-wake-failed", division=div.name, reason=reason, error=str(exc))
        return f"failed: {exc}"
    slept = slept_record(agent)
    state_file(agent).unlink(missing_ok=True)
    slept_at = _number(slept, "slept_at")
    log_event(
        "desk-wake",
        division=div.name,
        agent=agent,
        reason=reason,
        action=result.action,
        latency_s=round(time.time() - began, 3),
        slept_s=round(began - slept_at, 1) if slept_at else None,
        rss_kib=int(_number(slept, "rss_kib")),
    )
    return "started"


def wake_division(
    target: str,
    reason: str,
    *,
    runner: Runner | None = None,
    configured: Mapping[str, divisions.Division] | None = None,
    start: tuple[Ensure, str | PermSpec | None] = (oversee.ensure_oversee, None),
) -> str:
    """Start ``target``'s desk when its workspace is open with no live agent.

    Return ``skipped`` (no such division, or oversee), ``awake``, ``stopped`` (no
    workspace to wake in), ``started``, or ``failed: <why>``.
    """
    loaded = divisions.load_divisions() if configured is None else configured
    div = resolve(target, loaded)
    if div is None:
        return "skipped"
    run = make_runner("herdr") if runner is None else runner
    herdr = Herdr.read(run)
    if not herdr.workspaces:
        return "failed: herdr unavailable"
    leader = herdr.leader(div, loaded)
    if leader is None:
        return "stopped"
    if leader.name:
        return "awake"
    return _start(div, reason, run, loaded, start)


def desk_state(
    div: divisions.Division, herdr: Herdr, configured: Mapping[str, divisions.Division]
) -> str:
    """Describe one desk as ``awake``, ``sleeping`` or ``stopped`` with detail."""
    leader = herdr.leader(div, configured)
    if leader is None:
        return "stopped (no workspace)"
    if leader.name:
        return f"awake ({leader.status}, {leader.kind or 'unknown host'})"
    record = slept_record(divisions.agent_name(div))
    slept_at, rss = _number(record, "slept_at"), int(_number(record, "rss_kib"))
    if not slept_at:
        return "sleeping"
    since = time.strftime("%H:%M", time.localtime(slept_at))
    return f"sleeping since {since}, {rss // 1024} MiB freed"


def desk_lines(
    runner: Runner, configured: Mapping[str, divisions.Division]
) -> list[str]:
    """One line per division desk, then a count of each state."""
    herdr = Herdr.read(runner)
    if not herdr.workspaces:
        return ["desks: herdr unavailable"]
    rows = [
        (divisions.workspace_label(d), desk_state(d, herdr, configured))
        for d in configured.values()
    ]
    counts = {
        state: sum(1 for _, text in rows if text.startswith(state))
        for state in ("awake", "sleeping", "stopped")
    }
    width = max((len(label) for label, _ in rows), default=0)
    tally = ", ".join(f"{n} {state}" for state, n in counts.items())
    return [f"{label:<{width}}  {text}" for label, text in rows] + [
        f"desks: {tally}; oversee never sleeps"
    ]
