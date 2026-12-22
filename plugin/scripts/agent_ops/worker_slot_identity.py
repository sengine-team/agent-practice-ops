"""Check the worker process and its binding to an active slot."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import host_os
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.unit_scope import require

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.declare import Run

TOKEN = "AGENT_OPS_SLOT"


def process_identity(pid: int) -> str:
    boot = host_os.boot_id()
    if host_os.DARWIN:
        return f"{boot}/{pid}/{host_os.process_facts(pid).start}"
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[-1].split()
    if len(fields) < 20 or not fields[19].isdigit():
        raise ValueError("unverified process")
    start = fields[19]
    return f"{boot}/{pid}/{start}"


def exited(identity: str) -> bool:
    boot, pid, _ = identity.split("/")
    if boot != host_os.boot_id():
        return False
    try:
        return identity != process_identity(int(pid))
    except ProcessLookupError:
        return True
    except FileNotFoundError:
        if host_os.DARWIN:
            raise  # macOS has no /proc, so its absence proves no exit.
        return not Path(f"/proc/{pid}").exists()


@dataclass(frozen=True)
class WorkerConnection:
    """The process and pane that must match one worker-slot entry."""

    holder: str
    pane: str
    token: str
    identity: str

    @staticmethod
    def read(
        run: Run | None, holder: str, environ: Mapping[str, str]
    ) -> WorkerConnection:
        pane = environ.get("HERDR_PANE_ID", "")
        require(run and holder in run.sessions and pane, "worker session unbound")
        identity = process_identity(os.getpgid(os.getppid()))
        return WorkerConnection(holder, pane, environ.get(TOKEN, ""), identity)

    def require_not_retired(self, retired: JsonObject) -> None:
        for old in retired.values():
            if isinstance(old, JsonObject):
                require(
                    old.get("holder") != self.holder
                    and old.get("process") != self.identity,
                    "retired worker",
                )

    def require_current_slot(self, slot: JsonObject, tree: str, fresh: bool) -> None:
        require(
            slot.get("tree") == tree
            and slot.get("pane") == self.pane
            and slot.get("phase") in {"prompt", "active"}
            and self.token == ("" if slot.get("direct") else slot["generation"]),
            "worker generation mismatch",
        )
        require(
            slot.get("holder", self.holder) == self.holder
            and slot.get("process", self.identity) == self.identity
            and (fresh or slot.get("holder") == self.holder),
            "worker generation mismatch",
        )

    def require_unique_worker(self, slot: JsonObject, slots: JsonObject) -> None:
        for other in slots.values():
            if isinstance(other, JsonObject) and other is not slot:
                require(
                    other.get("holder") != self.holder
                    and other.get("process") != self.identity,
                    "duplicate worker",
                )


def update_tools(slot: JsonObject, tool: str, post: bool) -> None:
    tools = slot["tools"]
    if not is_list(tools):
        raise ValueError("invalid tool inventory")
    if tool:
        if post:
            if tool in tools:
                tools.remove(tool)
        else:
            tools.append(tool)
