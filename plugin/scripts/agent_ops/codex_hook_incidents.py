"""Observe Codex hook trust failures in standing Herdr desks."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions
from agent_ops.codex_hook_screen import foreground_group, occurrences
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field
from agent_ops.decision_owner import owner_labels
from agent_ops.decision_scan import rows_for
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

_ACTIVE = ("idle", "working", "done", "blocked")
_LINES = 120
_DESKS_PER_TICK = 12


def _brief(
    row: JsonObject, division: str, state: Path, observed: JsonObject, *, now: float
) -> None:
    session = row.get("agent_session")
    value = field(session, "value") if isinstance(session, JsonObject) else ""
    identity = f" Session {value}." if value else ""
    process = observed.get("process")
    origin = f" Process group {process}." if isinstance(process, int) else ""
    generation = field(observed, "generation")
    advisory = f" Installed Agent Ops generation {generation}." if generation else ""
    recovery = (
        "Let the current turn and background work finish. Verify the installed hook "
        "trust first. Save any unsent drafts, then exit in the same directory and run "
        "`codex --no-daemon resume SESSION_ID`. Confirm the transcript, queued work and "
        "hooks after resume."
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            division,
            f"Codex hook approval failure in {field(row, 'pane_id')}",
            f"Codex reported changed plugin contents.{identity}{origin}{advisory} "
            + recovery,
            severity="blocker",
        ),
        now=now,
        state_dir=state,
        reuse_open=True,
    )


def _observe(
    run: Runner, row: JsonObject, previous: JsonObject, generation: str
) -> JsonObject:
    pane = field(row, "pane_id")
    screen = run(
        ["pane", "read", pane, "--source", "recent-unwrapped", "--lines", str(_LINES)]
    )
    errors = occurrences(screen.stdout) if screen.returncode == 0 else []
    seen = previous.get("seen")
    history = [item for item in seen if isinstance(item, str)] if is_list(seen) else []
    if all(item in history for item in errors):
        return previous
    process = foreground_group(run, pane) or previous.get("process")
    return JsonObject(
        terminal=field(row, "terminal_id") or pane,
        process=process,
        generation=generation or previous.get("generation"),
        seen=list(dict.fromkeys([*history, *errors]))[-_LINES:],
    )


def _selected_desks(
    agents: list[JsonObject], labels: Mapping[str, str], now: float
) -> list[JsonObject]:
    desks = sorted(
        (
            row
            for row in agents
            if row.get("agent") == "codex"
            and row.get("agent_status") in _ACTIVE
            and field(row, "pane_id")
            and divisions.is_oversee_workspace(
                labels.get(field(row, "workspace_id"), "")
            )
        ),
        key=lambda row: field(row, "pane_id"),
    )
    offset = (int(now // 120) * _DESKS_PER_TICK) % max(len(desks), 1)
    return (desks[offset:] + desks[:offset])[:_DESKS_PER_TICK]


def scan(
    run: Runner,
    config: Mapping[str, divisions.Division],
    state: Path,
    generation: str,
    *,
    now: float,
) -> bool:
    """File one recovery brief when a desk process reports a new trust failure."""
    agents = rows_for(run, "agent")
    workspaces = rows_for(run, "workspace")
    if agents is None or workspaces is None:
        return False
    labels = {field(row, "workspace_id"): field(row, "label") for row in workspaces}
    owners = owner_labels(config)
    path = state / "codex-hook-incidents.json"
    with divisions.file_lock(path):
        saved = divisions.read_json_list(path)
        live = {field(row, "terminal_id") or field(row, "pane_id") for row in agents}
        records = {
            field(row, "terminal"): row
            for row in saved
            if field(row, "terminal") in live
        }
        for row in _selected_desks(agents, labels, now):
            terminal = field(row, "terminal_id") or field(row, "pane_id")
            previous = records.get(terminal, JsonObject())
            observed = _observe(run, row, previous, generation)
            if not observed:
                continue
            if not previous or any(
                observed.get(key) != previous.get(key)
                for key in ("process", "generation")
            ):
                owner = owners.get(labels[field(row, "workspace_id")], "oversee")
                _brief(row, owner, state, observed, now=now)
            records[terminal] = observed
        if list(records.values()) != saved:
            divisions.write_json_list(path, list(records.values()))
    return True


def _installed_generation() -> str:
    bin_dir = Path(os.environ.get("AGENT_RUNS_BIN_DIR") or Path.home() / ".local/bin")
    target = (bin_dir / "agent-ops").resolve()
    if len(target.parts) < 5:
        return ""
    project, revision, plugin, scripts, name = target.parts[-5:]
    if (project, plugin, scripts, name) == (
        "agent-practice-ops",
        "plugin",
        "scripts",
        "agent-ops",
    ):
        return revision if re.fullmatch(r"[a-f0-9]{40,64}", revision) else ""
    return ""


def tick(now: float) -> int:
    """Run a bounded read-only Herdr scan from the service tick."""
    return int(
        not scan(
            make_runner("herdr", seconds=0.75),
            divisions.load_divisions(),
            divisions.state_path(),
            _installed_generation(),
            now=now,
        )
    )
