"""Observe Codex hook trust failures across live Herdr panes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, oversee_sessions
from agent_ops.codex_hook_evidence import session_id
from agent_ops.codex_hook_records import new_incident, observe, terminal_id
from agent_ops.codex_hook_screen import read_panes
from agent_ops.decision_dialog import field
from agent_ops.decision_owner import metadata_owner, owner_labels
from agent_ops.decision_scan import rows_for
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.codex_hook_screen import PaneSnapshot
    from agent_ops.commands import Runner


def _rotate_desk(
    row: JsonObject, owner: str, config: Mapping[str, divisions.Division]
) -> str:
    """Request a desk rotation and return the equivalent command, or empty."""
    pane = field(row, "pane_id")
    div = divisions.find_division(owner, config)
    if div is None and owner != divisions.OVERSEE_DIVISION:
        return ""
    tag = div.tag if div is not None else None
    label = divisions.workspace_label(tag)
    if oversee_sessions.session_started_at(label, pane_id=pane) is None:
        return ""
    # The nudge mark makes the Stop hook and rotation tick rotate this pane once
    # its handoff note is ready; neither forces it.
    oversee_sessions.mark_nudged(label)
    target = f" {tag}" if tag else ""
    return f"agent-ops oversee{target} --rotate --handoff-pane {pane}"


@dataclass(frozen=True)
class _Incident:
    row: JsonObject
    division: str
    observed: JsonObject
    rotation: str


def _brief(incident: _Incident, state: Path, *, now: float) -> None:
    row, division, observed = incident.row, incident.division, incident.observed
    rotation = incident.rotation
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
        "This standing desk has a checkpointed rotation queued, the same as "
        f"`{rotation}`. "
        "Write the handoff note; the desk rotates to a fresh Codex session at its "
        "next stop with that note ready. Do not force the rotation."
        if rotation
        else "Let the current turn and background work finish. Verify the installed hook "
        "trust first. Save any unsent drafts, then use "
        "`agent-ops codex-hook-incidents --resume-pane PANE` to check readiness and get "
        "the resume command before exiting. Confirm the transcript, queued work and hooks after resume."
    )
    title = f"Codex hook approval failure in {field(row, 'pane_id')}"
    summary = (
        f"Codex reported changed plugin contents.{identity}{origin}{advisory} "
        f"Plugin {relation}. " + recovery
    )
    item = briefs.BriefInput(division, title, summary, severity="blocker")
    _ = briefs.file_or_escalate(
        division,
        title,
        lambda: briefs.add_brief(item, now=now, state_dir=state, reuse_open=True),
        summary,
    )


@dataclass(frozen=True)
class Scan:
    """The installed generation and optional app-server evidence for a scan."""

    generation: str
    events: Mapping[str, list[JsonObject]] | None = None


def _active(rows: Sequence[JsonObject]) -> list[JsonObject]:
    return [
        row
        for row in rows
        if row.get("agent") == "codex"
        and row.get("agent_status") != "exited"
        and field(row, "pane_id")
    ]


@dataclass(frozen=True)
class _Batch:
    rows: list[JsonObject]
    spaces: dict[str, JsonObject]
    evidence: dict[str, list[JsonObject]]
    snapshots: dict[str, PaneSnapshot]


def _persist(
    batch: _Batch,
    config: Mapping[str, divisions.Division],
    state: Path,
    generation: str,
    *,
    now: float,
) -> None:
    owners = owner_labels(config)
    path = state / "codex-hook-incidents.json"
    with divisions.file_lock(path):
        saved = divisions.read_json_list_strict(path)
        live = {terminal_id(row) for row in batch.rows}
        records = {
            field(row, "terminal"): row
            for row in saved
            if field(row, "terminal") in live
        }
        for row in batch.rows:
            terminal = terminal_id(row)
            previous = records.get(terminal, JsonObject())
            pane = field(row, "pane_id")
            snapshot = batch.snapshots.get(pane)
            if snapshot is None:
                continue
            observed = observe(
                row, previous, generation, batch.evidence[pane], snapshot
            )
            if new_incident(observed, previous):
                space = batch.spaces.get(field(row, "workspace_id"), JsonObject())
                owner = owners.get(field(space, "label")) or metadata_owner(
                    row, space, config
                )
                desk = owner or "oversee"
                rotation = _rotate_desk(row, desk, config)
                _brief(_Incident(row, desk, observed, rotation), state, now=now)
            if observed:
                records[terminal] = observed
        if list(records.values()) != saved:
            divisions.write_json_list(path, list(records.values()))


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
    events = options.events or {}
    evidence = {field(row, "pane_id"): events.get(session_id(row), []) for row in rows}
    snapshots = read_panes(
        run, {pane: bool(items) for pane, items in evidence.items()}, now=now
    )
    snapshot = _Batch(rows, spaces, evidence, snapshots)
    _persist(snapshot, config, state, options.generation, now=now)
    return len(snapshots) == len(evidence) and all(
        item.read_ok for item in snapshots.values()
    )
