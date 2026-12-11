"""Observe Codex hook trust failures across live Herdr panes."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions
from agent_ops.codex_hook_evidence import read_events, resume_command, session_id
from agent_ops.codex_hook_screen import occurrences, process_info
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field
from agent_ops.decision_owner import metadata_owner, owner_labels
from agent_ops.decision_scan import rows_for
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Mapping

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
    errors.extend(f"{item.get('id')}:{item.get('at')}" for item in evidence)
    seen = previous.get("seen")
    history = [item for item in seen if isinstance(item, str)] if is_list(seen) else []
    if all(item in history for item in errors):
        return previous
    process = process_info(run, pane).get("foreground_process_group_id")
    if process is None:
        return previous
    if process != previous.get("process"):
        history = []
    plugins = sorted({field(item, "plugin") for item in evidence})
    return JsonObject(
        terminal=field(row, "terminal_id") or pane,
        process=process,
        session=session_id(row),
        generation=generation or previous.get("generation"),
        plugins=plugins or (previous.get("plugins") if history else []),
        evidence=evidence or (previous.get("evidence") if history else []),
        seen=list(dict.fromkeys([*history, *errors]))[-_LINES:],
    )


def scan(
    run: Runner,
    config: Mapping[str, divisions.Division],
    state: Path,
    generation: str,
    *,
    now: float,
    events: Mapping[str, list[JsonObject]] | None = None,
) -> bool:
    """File recovery briefs when a live Codex pane reports a new trust failure."""
    agents = rows_for(run, "agent")
    workspaces = rows_for(run, "workspace")
    if agents is None or workspaces is None:
        return False
    spaces = {field(row, "workspace_id"): row for row in workspaces}
    rows = [
        row
        for row in agents
        if row.get("agent") == "codex"
        and row.get("agent_status") != "exited"
        and field(row, "pane_id")
    ]
    owners = owner_labels(config)
    path = state / "codex-hook-incidents.json"
    with divisions.file_lock(path):
        saved = divisions.read_json_list(path)
        live = {field(row, "terminal_id") or field(row, "pane_id") for row in rows}
        records = {
            field(row, "terminal"): row
            for row in saved
            if field(row, "terminal") in live
        }
        for row in rows:
            terminal = field(row, "terminal_id") or field(row, "pane_id")
            previous = records.get(terminal, JsonObject())
            evidence = events.get(session_id(row), []) if events else []
            observed = _observe(run, row, previous, generation, evidence)
            if not observed:
                continue
            if not previous or any(
                observed.get(key) != previous.get(key)
                for key in ("process", "generation", "plugins", "session")
            ):
                space = spaces.get(field(row, "workspace_id"), JsonObject())
                owner = (
                    owners.get(field(space, "label"))
                    or metadata_owner(row, space, config)
                    or "oversee"
                )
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


def tick(args: Namespace, now: float) -> int:
    """Scan the live panes or prepare an owner-controlled resume from one idle pane."""
    run = make_runner("herdr", seconds=0.75)
    pane: object = args.resume_pane
    path: object = args.events
    try:
        if isinstance(pane, str):
            command = resume_command(run, pane)
            print(f"Exit Codex in {pane}, then run in the same pane:\n{command}")
            return 0
        events = read_events(Path(path)) if isinstance(path, str) else None
    except (OSError, ValueError) as exc:
        print(str(exc))
        return 1
    return int(
        not scan(
            run,
            divisions.load_divisions(),
            divisions.state_path(),
            _installed_generation(),
            now=now,
            events=events,
        )
    )
