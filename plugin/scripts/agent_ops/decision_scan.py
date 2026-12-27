"""Read visible Herdr dialogs within a fixed per-tick command budget."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.decision_dialog import field, identify, is_desk_question
from agent_ops.decision_owner import metadata_owner, owner_labels, unread_local_panes
from agent_ops.decision_owner import recovery_target as recovery_target
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.decision_dialog import Dialog

GENERAL = "oversee"
_MAX_READS = 16


def rows_for(run: Runner, noun: str) -> list[JsonObject] | None:
    return rows_from_result(run([noun, "list"]), noun)


def rows_from_result(result: CommandResult, noun: str) -> list[JsonObject] | None:
    payload = loads_object(result.stdout) if result.returncode == 0 else None
    envelope = payload.get("result") if payload is not None else None
    rows = envelope.get(f"{noun}s") if isinstance(envelope, JsonObject) else None
    return (
        [row for row in rows if isinstance(row, JsonObject)] if is_list(rows) else None
    )


def _is_desk(row: JsonObject, labels: Mapping[str, str]) -> bool:
    aliases = (GENERAL, "oversee-runs")
    return bool(field(row, "name")) and (
        field(row, "name") in aliases
        or labels.get(field(row, "workspace_id")) in aliases
    )


def desk(rows: Sequence[JsonObject], labels: Mapping[str, str]) -> JsonObject:
    matches = [row for row in rows if _is_desk(row, labels)]
    return matches[0] if len(matches) == 1 else JsonObject()


@dataclass(frozen=True)
class Snapshot:
    dialogs: tuple[Dialog, ...]
    observed: frozenset[str]
    blocked_leads: frozenset[str]
    desk: JsonObject
    local_questions: frozenset[tuple[str, str]]
    agent_panes: frozenset[str] | None = None


def _resting_panes(agents: Sequence[JsonObject]) -> set[str]:
    return {
        pane
        for row in agents
        if row.get("agent_status") in ("idle", "working", "done")
        and (pane := field(row, "pane_id"))
    }


def _selected(blocked: list[JsonObject], now: float, only: str) -> list[JsonObject]:
    if only:
        return [row for row in blocked if row.get("pane_id") == only][:_MAX_READS]
    blocked.sort(key=lambda row: field(row, "pane_id"))
    offset = (int(now // 120) * _MAX_READS) % max(len(blocked), 1)
    return list(islice(blocked[offset:] + blocked[:offset], _MAX_READS))


def _blocked_leads(
    rows: Sequence[JsonObject],
    leaders: Mapping[str, str],
    labels: Mapping[str, str],
    owners: Mapping[str, str],
) -> frozenset[str]:
    matched: set[str] = set()
    for row in rows:
        name = field(row, "name")
        label = labels.get(field(row, "workspace_id"), "")
        owner = leaders.get(name)
        if name.startswith("ovr-") and divisions.is_oversee_workspace(label):
            owner = owner or owners.get(label)
        if owner:
            matched.add(owner)
    return frozenset(matched)


def _read_visible(
    run: Runner, rows: Sequence[JsonObject]
) -> Iterator[tuple[JsonObject, str, str]]:
    for row in rows:
        pane = field(row, "pane_id")
        if not pane:
            continue
        screen = run(["pane", "read", pane, "--source", "visible", "--lines", "42"])
        if screen.returncode == 0 and screen.stdout.strip():
            yield row, pane, screen.stdout


def collect(
    run: Runner, config: Mapping[str, divisions.Division], *, now: float, only: str = ""
) -> Snapshot | None:
    agents = rows_for(run, "agent")
    workspaces = rows_for(run, "workspace")
    if agents is None or workspaces is None:
        return None
    spaces = {field(row, "workspace_id"): row for row in workspaces}
    labels = {wid: field(row, "label") for wid, row in spaces.items()}
    leaders = {divisions.agent_name(div): div.name for div in config.values()}
    owners = owner_labels(config)
    blocked = [row for row in agents if row.get("agent_status") == "blocked"]
    observed = _resting_panes(agents)
    dialogs: list[Dialog] = []
    local_questions = unread_local_panes(blocked, labels, owners)
    for row, pane, screen in _read_visible(run, _selected(blocked, now, only)):
        observed.add(pane)
        wid = field(row, "workspace_id")
        label = labels.get(wid, "")
        workspace_owner = owners.get(label)
        local_owner = owners.get(label, label)
        local_questions.discard((pane, local_owner))
        owner = leaders.get(field(row, "name"), workspace_owner)
        owner = owner or metadata_owner(row, spaces.get(wid, JsonObject()), config)
        dialog = identify(row, owner or GENERAL, screen)
        if is_desk_question(row, dialog, screen):
            if _is_desk(row, labels):
                continue
            if dialog.division == local_owner:
                local_questions.add((pane, dialog.division))
        dialogs.append(dialog)
    return Snapshot(
        tuple(dialogs),
        frozenset(observed),
        _blocked_leads(blocked, leaders, labels, owners),
        desk(agents, labels),
        frozenset(local_questions),
        frozenset(field(row, "pane_id") for row in agents),
    )
