"""Retire what no longer needs delivery: gone workers' pointers and spent reminders."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from agent_ops import divisions, message_receipt_parse, wake
from agent_ops import message_receipts as receipts
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.message_pointer import PointerResult

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.message_receipts import MessageReceipt

GRACE_S = 1800.0


def _deskless_workers() -> dict[str, str]:
    raw = wake.pointer_queues()
    cfg = divisions.load_divisions() if raw else {}
    return {
        q: t
        for q, t in raw.items()
        if q.startswith("agent:")
        and not divisions.find_desk(t, cfg)
        and not divisions.find_desk(q.removeprefix("agent:"), cfg)
    }


def _past_grace(queue: str, now: float) -> bool:
    try:
        return now - wake.pointer_mark(queue).stat().st_mtime > GRACE_S
    except OSError:
        return False


def _agent_names(runner: Runner) -> set[str] | None:
    names: set[str] = set()
    result = runner(["agent", "list"])
    data = loads_object(result.stdout) if result.returncode == 0 else None
    reply = data.get("result") if data else None
    rows = reply.get("agents") if isinstance(reply, JsonObject) else None
    if not is_list(rows):
        return None
    for row in rows:
        if (
            not isinstance(row, JsonObject)
            or not isinstance(row.get("name"), str)
            or not row["name"]
        ):
            return None
        names.update((str(row["name"]), str(row.get("pane_id", ""))))
    return names


def _inventory(herdr: Runner) -> set[str] | None:
    names: set[str] = set()
    machines = {
        machine for _, machine in message_receipt_parse.offload_herdr_machines()
    }
    for machine in ("", *sorted(machines)):
        runner = (
            message_receipt_parse.bind_machine(herdr, machine) if machine else herdr
        )
        found = _agent_names(runner)
        if found is None:
            return None
        names.update(found)
    return names


def retire_gone_workers(herdr: Runner, only: str = "") -> list[PointerResult]:
    """Drop pointers older than 30 minutes owed to absent desk-less workers.

    The unread inbox stays; garden reports it as a closed worker's inbox.
    """
    now = time.time()
    stale = {
        q: t
        for q, t in _deskless_workers().items()
        if (not only or q == only) and _past_grace(q, now)
    }
    if not stale or (live := _inventory(herdr)) is None:
        return []
    out: list[PointerResult] = []
    for queue, target in stale.items():
        name = target or queue.removeprefix("agent:")
        with wake.pointer_lock(queue):
            mark = wake.pointer_mark(queue)
            keys = {
                name,
                queue.removeprefix("agent:"),
                divisions.agent_target_name(name),
                name.split("/")[-1].split("#")[0],
            } - {""}
            if (
                keys & live
                or mark.is_symlink()
                or not _past_grace(queue, now)
                or wake.pointer_request(mark)[0] != target
            ):
                continue
            wake.pointer_mark(queue).unlink(missing_ok=True)
        out.append(
            PointerResult(
                queue, name, False, f"retired pointer: worker {name!r} is gone"
            )
        )
    return out


def open_receipts(root: Path | None, *, expire: bool) -> list[MessageReceipt]:
    """The receipts still worth acting on: spent commit reminders are left out.

    With ``expire``, an undelivered spent one is also closed, so nothing retries
    or escalates it.
    """
    spent = wake.obsolete_decision_receipts(wake.resolve_state_dir(root))
    live: list[MessageReceipt] = []
    for rec in receipts.list_receipts(root=root):
        if rec.id not in spent:
            live.append(rec)
        elif expire:
            _expire(rec, root)
    return live


def _expire(rec: MessageReceipt, root: Path | None) -> None:
    with receipts.send_lock(rec.id, root):
        current = receipts.load_receipt(rec.id, root=root) or rec
        if receipts.undelivered(current):
            gone = receipts.ReceiptUpdate(
                state="expired", detail="the dispatch worktree was removed"
            )
            _ = receipts.update_receipt(current, gone, root=root)
