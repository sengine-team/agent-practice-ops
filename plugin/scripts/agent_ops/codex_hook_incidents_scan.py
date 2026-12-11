"""Observe Codex hook trust failures across live Herdr panes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions
from agent_ops.codex_hook_evidence import session_id
from agent_ops.codex_hook_screen import occurrences, process_info
from agent_ops.decision_dialog import field
from agent_ops.decision_owner import metadata_owner, owner_labels
from agent_ops.decision_scan import rows_for
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner

_LINES = 120


def _brief(
    row: JsonObject, division: str, state: Path, observed: JsonObject, *, now: float
) -> None:
    value = session_id(row)
    identity = f" Session {value}." if value else ""
    process = observed.get("process")
    origin = f" Process group {process}." if isinstance(process, int) else ""
    generation = field(observed, "generation")
    advisory = f" Installed Agent Ops generation {generation}." if generation else ""
    plugins = observed.get("plugins")
    relation = (
        ", ".join(str(plugin) for plugin in plugins)
        if is_list(plugins) and plugins
        else "unknown (Codex terminal output omits the plugin)"
    )
    recovery = (
        "Let the current turn and background work finish. Verify the installed hook "
        "trust first. Save any unsent drafts, then exit in the same directory and run "
        "`codex --no-daemon resume SESSION_ID`. Confirm the transcript, queued work and "
        "hooks after resume. Use agent-ops codex-hook-incidents --resume-pane PANE to check readiness."
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            division,
            f"Codex hook approval failure in {field(row, 'pane_id')}",
            f"Codex reported changed plugin contents.{identity}{origin}{advisory} Plugin {relation}. "
            + recovery,
            severity="blocker",
        ),
        now=now,
        state_dir=state,
        reuse_open=True,
    )


def _seen(row: JsonObject) -> list[str]:
    value = row.get("seen")
    return [item for item in value if isinstance(item, str)] if is_list(value) else []


def _event_key(item: JsonObject) -> str:
    return f"{item.get('turn')}:{item.get('id')}:{item.get('at')}"


def _observe(
    run: Runner,
    row: JsonObject,
    previous: JsonObject,
    generation: str,
    evidence: list[JsonObject],
) -> JsonObject:
    pane = field(row, "pane_id")
    screen = run(
        ["pane", "read", pane, "--source", "recent-unwrapped", "--lines", str(_LINES)]
    )
    errors = occurrences(screen.stdout) if screen.returncode == 0 else []
    errors.extend(_event_key(item) for item in evidence)
    history = _seen(previous)
    if all(item in history for item in errors):
        return previous
    process = process_info(run, pane).get("foreground_process_group_id")
    if process is None:
        return previous
    if process != previous.get("process"):
        evidence = [item for item in evidence if _event_key(item) not in history]
        history = []
        previous = JsonObject()
    plugins = sorted({field(item, "plugin") for item in evidence})
    return JsonObject(
        terminal=field(row, "terminal_id") or pane,
        process=process,
        session=session_id(row),
        generation=generation or previous.get("generation"),
        plugins=plugins or previous.get("plugins", []),
        evidence=evidence or previous.get("evidence", []),
        seen=list(dict.fromkeys([*history, *errors]))[-_LINES:],
    )


@dataclass(frozen=True)
class Scan:
    """The installed generation and optional app-server evidence for a scan."""

    generation: str
    events: Mapping[str, list[JsonObject]] | None = None


def _terminal(row: JsonObject) -> str:
    return field(row, "terminal_id") or field(row, "pane_id")


def _active(rows: Sequence[JsonObject]) -> list[JsonObject]:
    return [
        row
        for row in rows
        if row.get("agent") == "codex"
        and row.get("agent_status") != "exited"
        and field(row, "pane_id")
    ]


def _new_incident(observed: JsonObject, previous: JsonObject) -> bool:
    return bool(observed) and any(
        observed.get(key) != previous.get(key)
        for key in ("process", "generation", "plugins", "session")
    )


def scan(
    run: Runner,
    config: Mapping[str, divisions.Division],
    state: Path,
    options: Scan,
    *,
    now: float,
) -> bool:
    """File recovery briefs when a live Codex pane reports a new trust failure."""
    agents = rows_for(run, "agent")
    workspaces = rows_for(run, "workspace")
    if agents is None or workspaces is None:
        return False
    spaces = {field(row, "workspace_id"): row for row in workspaces}
    rows = _active(agents)
    owners = owner_labels(config)
    path = state / "codex-hook-incidents.json"
    with divisions.file_lock(path):
        saved = divisions.read_json_list(path)
        live = {_terminal(row) for row in rows}
        records = {
            field(row, "terminal"): row
            for row in saved
            if field(row, "terminal") in live
        }
        for row in rows:
            terminal = _terminal(row)
            previous = records.get(terminal, JsonObject())
            evidence = (options.events or {}).get(session_id(row), [])
            observed = _observe(run, row, previous, options.generation, evidence)
            if _new_incident(observed, previous):
                space = spaces.get(field(row, "workspace_id"), JsonObject())
                owner = owners.get(field(space, "label")) or metadata_owner(
                    row, space, config
                )
                _brief(row, owner or "oversee", state, observed, now=now)
            if observed:
                records[terminal] = observed
        if list(records.values()) != saved:
            divisions.write_json_list(path, list(records.values()))
    return True
