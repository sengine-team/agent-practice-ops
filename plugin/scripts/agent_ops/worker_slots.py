"""Persistent admission for explicitly capped unit plans, under run then claims."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import paths, runs, units
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.unit_scope import record, require
from agent_ops.worker_slot_admission import Admission, SlotRequest, capped
from agent_ops.worker_slot_identity import TOKEN, process_identity
from agent_ops.worker_slot_store import SLOTS, can_release, occupied, pending, save

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

__all__ = [
    "SLOTS",
    "TOKEN",
    "Admission",
    "SlotRequest",
    "can_release",
    "capped",
    "finish_tool",
    "occupied",
    "pending",
    "process_identity",
    "transition",
]


def finish_tool(
    repo: Path, run_id: str, holder: str, environ: Mapping[str, str], tool: str
) -> None:
    """Account for completion even if the tool itself released its claim."""
    path = paths.run_dir(run_id) / SLOTS
    if not path.exists():
        return
    folder = units.units_dir(repo, run_id)
    if folder is None:
        return
    with runs.file_lock(folder / "claims"):
        data = record(path)
        if not data or not isinstance(slots := data.get("slots"), JsonObject):
            return
        for slot in slots.values():
            if not isinstance(slot, JsonObject) or slot.get("holder") != holder:
                continue
            tools = slot.get("tools")
            if (
                slot.get("pane") == environ.get("HERDR_PANE_ID")
                and slot.get("process") == process_identity(os.getpgid(os.getppid()))
                and (slot.get("direct") or slot.get("generation") == environ.get(TOKEN))
                and is_list(tools)
                and tool in tools
            ):
                tools.remove(tool)
                save(path, data)
            return


def transition(
    request: SlotRequest,
    action: str,
    *,
    generation: str = "",
    pane: str = "",
    identity: str = "",
) -> str:
    repo, run_id = request.repo, request.run_id
    folder = units.units_dir(repo, run_id)
    if folder is None:
        raise ValueError("missing run")
    with (
        runs.file_lock(paths.run_dir(run_id) / "run.json"),
        runs.file_lock(folder / "claims"),
    ):
        a = Admission(request, units.plan_state(repo, run_id))
        if not a.limit:
            require(not generation, "worker policy changed")
            return ""
        if action == "launch":
            slot = a.create("launch")
        else:
            slot = _transition_slot(a, request.unit, request.tree, generation)
            _advance_slot(slot, action, pane, identity)
        save(a.path, a.data)
        return str(slot["generation"])


def _transition_slot(
    admission: Admission, unit: str, tree: str, generation: str
) -> JsonObject:
    """Return the current launch slot after confirming its generation."""
    slot = admission.slots.get(unit)
    if (
        not isinstance(slot, JsonObject)
        or not generation
        or slot.get("generation") != generation
        or slot.get("tree") != tree
    ):
        raise ValueError("stale launch")
    return slot


def _advance_slot(slot: JsonObject, action: str, pane: str, identity: str) -> None:
    """Move a validated slot through one launcher state transition."""
    if action == "resume":
        require(
            slot.get("phase") == "waiting"
            and slot.get("pane") == pane
            and identity
            and slot.get("process") == identity,
            "unverified resume",
        )
        slot["phase"] = "prompt"
        return
    if action == "active":
        require(
            slot.get("phase") == "prompt" and slot.get("pane") == pane,
            "stale prompt",
        )
        slot["phase"] = "active"
        return
    require(
        slot.get("phase") == "launch" and pane and action in {"waiting", "prompt"},
        "stale launch",
    )
    slot.update(phase=action, pane=pane)
    if identity:
        slot["process"] = identity
