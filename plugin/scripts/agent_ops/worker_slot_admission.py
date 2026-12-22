"""Bind admission to the current plan, inventory and worker identity."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, final

from agent_ops import paths, runs, unit_scope, units
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.tiers import is_read_only_mode
from agent_ops.unit_scope import record, require
from agent_ops.worker_slot_identity import WorkerConnection, update_tools
from agent_ops.worker_slot_store import SLOTS, account, drained, occupied, save

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.declare import Run


@dataclass(frozen=True)
class SlotRequest:
    repo: Path
    run_id: str
    unit: str
    tree: str
    now: float


def capped(state: units.PlanState) -> int | None:
    policy = state.approval.units.run_policy if state.approval else None
    return policy.max_workers if policy else None


@final
class Admission:
    """Caller must hold claims.lock until the associated lease update ends."""

    def __init__(
        self,
        request: SlotRequest,
        state: units.PlanState,
        current: Run | None = None,
    ):
        repo, run_id, unit = request.repo, request.run_id, request.unit
        self.path = paths.run_dir(run_id) / SLOTS
        self.unit = unit
        self.tree = request.tree
        self.slots = JsonObject()
        self.retired = JsonObject()
        self.data = JsonObject()
        self.run = current or runs.load_run(run_id)
        require(unit_scope.ready(repo, run_id), "scope held")
        if state.held or not state.approval or not state.units:
            raise ValueError("approval held")
        row = next((u for u in state.units.units if u.id == unit), None)
        if row is None:
            raise ValueError("unknown unit")
        self.limit = None if is_read_only_mode(row.mode) else capped(state)
        if self.limit is None:
            if not is_read_only_mode(row.mode):
                require(not occupied(run_id), "prior worker inventory still occupied")
            return
        self._require_active(repo, run_id, request.now, row.status)
        folder = units.units_dir(repo, run_id)
        if folder is None:
            raise ValueError("missing unit store")
        binding = [str(repo.resolve()), run_id, state.approval.plan_sha, self.limit]
        self._load(binding)
        writable = {u.id for u in state.units.units if not is_read_only_mode(u.mode)}
        account(self.slots, self.retired, folder, writable)
        self._retire_drained(folder)
        require(len(self.slots) <= self.limit, "worker cap exceeded")

    def _require_active(self, repo: Path, run_id: str, now: float, status: str) -> None:
        run = self.run
        if not run or run.id != run_id or not run.units_repo:
            raise unit_scope.FileScopeError("inactive worker run or unit")
        active = (
            run.status == "running"
            and run.draining_since is None
            and now < run.deadline
        )
        require(
            Path(run.units_repo).resolve() == repo.resolve()
            and active
            and status in ("todo", "claimed"),
            "inactive worker run or unit",
        )

    def _load(self, binding: list[str | int]) -> None:
        data = record(self.path)
        required = self.path.with_suffix(".required")
        if data is None:
            require(record(required) is None, "worker inventory missing")
            data = JsonObject(binding=binding, slots=self.slots, retired=self.retired)
            save(required, JsonObject(binding=binding))
            save(self.path, data)
        require(
            record(required) == {"binding": binding},
            "worker inventory identity changed",
        )
        slots, retired = data.get("slots"), data.get("retired")
        if (
            data.get("binding") != binding
            or not isinstance(slots, JsonObject)
            or not isinstance(retired, JsonObject)
        ):
            raise ValueError("invalid worker slot inventory")
        self.data, self.slots, self.retired = data, slots, retired

    def _retire_drained(self, folder: Path) -> None:
        slots, retired = self.slots, self.retired
        for key, slot in list(slots.items()):
            if (
                not isinstance(slot, JsonObject)
                or not slot.get("generation")
                or not is_list(slot.get("tools"))
            ):
                raise ValueError("invalid worker slot")
            identity = slot.get("process")
            if drained(folder, key, slot):
                retired[str(slot["generation"])] = JsonObject(
                    unit=key, holder=slot.get("holder"), process=identity
                )
                del slots[key]
                save(self.path, self.data)

    def create(self, phase: str) -> JsonObject:
        if not self.limit or self.unit in self.slots or len(self.slots) >= self.limit:
            raise ValueError("worker already reserved or limit reached")
        slot = JsonObject(
            generation=secrets.token_hex(24), phase=phase, tree=self.tree, tools=[]
        )
        self.slots[self.unit] = slot
        return slot

    def worker(
        self,
        holder: str,
        environ: Mapping[str, str],
        *,
        fresh: bool = False,
        event: tuple[str, bool] = ("", False),
    ) -> None:
        if self.limit is None:
            return
        worker = WorkerConnection.read(self.run, holder, environ)
        worker.require_not_retired(self.retired)
        slot = self._worker_slot(worker, fresh)
        worker.require_current_slot(slot, self.tree, fresh)
        worker.require_unique_worker(slot, self.slots)
        slot.update(holder=worker.holder, process=worker.identity)
        update_tools(slot, *event)
        save(self.path, self.data)

    def _worker_slot(self, worker: WorkerConnection, fresh: bool) -> JsonObject:
        slot = self.slots.get(self.unit)
        if slot is None and fresh and not worker.token:
            slot = self.create("active")
            slot.update(pane=worker.pane, direct=True)
        if not isinstance(slot, JsonObject):
            raise ValueError("worker slot missing")
        return slot
