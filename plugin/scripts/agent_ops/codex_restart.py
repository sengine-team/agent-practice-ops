"""Compare a saved host inventory with fresh panes and successful Codex hook events."""

from __future__ import annotations

import os
import re
import socket
import time
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.codex_hook_evidence import object_field, process_bound, session_id
from agent_ops.codex_hook_screen import embedded_argv, process_info
from agent_ops.decision_dialog import field
from agent_ops.decision_scan import rows_for
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner


from agent_ops.codex_restart_identity import restart_reason as _reason
from agent_ops.codex_restart_identity import snapshot_host as _host
from agent_ops.codex_restart_identity import snapshot_sessions as _sessions


def _started(group: object) -> float | None:
    """Bind evidence to the replacement process, including same-version restarts."""
    if type(group) is not int or group <= 0:
        return None
    try:
        stat = Path(f"/proc/{group}/stat").read_text()
        ticks = int(stat.rsplit(")", 1)[1].split()[19])
        boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError, AttributeError):
        return None


def inventory(
    run: Runner,
    now: float,
    inspect: Callable[[Runner, str], str],
    settings: Callable[[list[str]], tuple[list[str], dict[str, str]]],
) -> JsonObject:
    """Never persist screen text, launch arguments, prompts or drafts."""
    agents = rows_for(run, "agent")
    panes = rows_for(run, "pane")
    if agents is None or panes is None:
        raise ValueError("Cannot read the Herdr inventory")
    tabs = {field(p, "pane_id"): p for p in panes}
    sessions: list[JsonObject] = []
    for row in agents:
        if row.get("agent") != "codex" or row.get("agent_status") == "exited":
            continue
        pane = field(row, "pane_id")
        source = tabs.get(pane, JsonObject())
        info = process_info(run, pane)
        flags: dict[str, str] = {}
        try:
            argv = embedded_argv(info)
            _, flags = settings(argv)
            _ = inspect(run, pane)
            status = "ready"
        except ValueError:
            status = "deferred"
        sessions.append(
            JsonObject(
                session=session_id(row),
                pane=pane,
                tab=field(source, "tab_id"),
                workspace=field(source, "workspace_id"),
                cwd=field(row, "cwd"),
                bound=process_bound(
                    info.get("foreground_process_group_id"), pane, source
                ),
                started=_started(info.get("foreground_process_group_id")),
                process=info.get("foreground_process_group_id"),
                model=flags.get("model", ""),
                effort=flags.get("model_reasoning_effort", ""),
                status=status,
            )
        )
    return JsonObject(host=socket.gethostname(), captured=now, sessions=sessions)


def _events(
    path: Path, since: float, now: float, market: str, version: str
) -> dict[str, float]:
    latest: dict[str, tuple[float, int, bool]] = {}
    with path.open("rb") as stream:
        for sequence, raw in enumerate(stream):
            row = loads_object(raw.decode(errors="replace"))
            if not row or row.get("method") != "hook/completed":
                continue
            params = object_field(row, "params")
            hook = object_field(params, "run")
            moment = _event_moment(hook)
            if moment is None or not _is_installed_event(
                hook, moment, since, now, (market, version)
            ):
                continue
            session = field(params, "threadId")
            if not session:
                continue
            _remember_event(latest, session, moment, sequence, hook)
    return {
        session: moment for session, (moment, _, passed) in latest.items() if passed
    }


def _event_moment(hook: JsonObject) -> float | None:
    stamp = hook.get("startedAt")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return None
    moment = stamp / 1000 if stamp > 10**12 else stamp
    return moment if isfinite(moment) else None


def _is_installed_event(
    hook: JsonObject,
    moment: float,
    since: float,
    now: float,
    bundle: tuple[str, str],
) -> bool:
    source = Path(field(hook, "sourcePath"))
    market, version = bundle
    expected = (market, "agent-ops", version, "hooks", "hooks.json")
    return since < moment <= now and source.parts[-5:] == expected


def _remember_event(
    latest: dict[str, tuple[float, int, bool]],
    session: str,
    moment: float,
    sequence: int,
    hook: JsonObject,
) -> None:
    prior = latest.get(session)
    if prior is None or (moment, sequence) > prior[:2]:
        latest[session] = (
            moment,
            sequence,
            hook.get("status") == "completed" and hook.get("source") == "plugin",
        )


def verify(
    previous: Path,
    events: Path,
    current: JsonObject,
    revision: str,
    bundle: tuple[str, str],
) -> JsonObject:
    """Defer every unverified original session, even if the old pane disappeared."""
    old = loads_object(previous.read_text(encoding="utf-8"))
    current_host = _host(current)
    if (
        not old
        or _host(old) != current_host
        or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", revision)
    ):
        raise ValueError("Need a matching host inventory and installed revision")
    start, end = old.get("captured"), current.get("captured")
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, (float, int))
        or not isinstance(end, (float, int))
        or not 0 < start < end
        or not isfinite(end)
    ):
        raise ValueError("Invalid inventory capture window")
    ok = _events(events, start, end, *bundle)
    active = _sessions(current)
    originals = _sessions(old)
    results: list[JsonObject] = []
    for row in originals:
        reason = _reason(row, active, ok, start)
        if sum(s.get("session") == row.get("session") for s in originals) != 1:
            reason = "duplicate original thread"
        results.append(
            JsonObject(
                session=row.get("session"), pane=row.get("pane"), deferred=reason
            )
        )
    return JsonObject(
        host=current_host,
        revision=revision,
        sessions=results,
        checks=JsonObject(codex_restarted=all(not r["deferred"] for r in results)),
    )
