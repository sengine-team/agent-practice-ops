"""A pointer owed to a gone desk-less worker is retired, not held forever."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from agent_ops import handoffs, message_delivery, pointer_retire, wake
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Callable

QUEUE = "agent:ao-gone-1"


def _deskless_pointer(age: float) -> None:
    _ = handoffs.add_handoff(
        handoffs.HandoffInput(QUEUE, "Note", "m", inbox=True), now=1.0
    )
    mark = wake.pointer_mark(QUEUE)
    _ = mark.write_text("ao-gone-1\nh-message-x", encoding="utf-8")
    old = mark.stat().st_mtime - age
    os.utime(mark, (old, old))


def _herdr(code: int) -> Callable[[list[str]], CommandResult]:
    def run(argv: list[str]) -> CommandResult:
        if argv[:2] == ["agent", "list"]:
            return CommandResult(code, json.dumps({"result": {"agents": []}}))
        return CommandResult(1, "")

    return run


def test_stale_pointer_for_gone_deskless_worker_is_retired() -> None:
    _deskless_pointer(age=3600)
    results = message_delivery.flush_pointers(herdr=_herdr(0))
    assert [r.detail for r in results] == [
        "retired pointer: worker 'ao-gone-1' is gone"
    ]
    assert not wake.pointer_mark(QUEUE).exists()
    assert handoffs.list_handoffs(QUEUE, inbox=True)


def test_fresh_pointer_for_absent_worker_is_held() -> None:
    _deskless_pointer(age=0)
    results = message_delivery.flush_pointers(herdr=_herdr(0))
    assert [r.detail for r in results] == ["no Herdr agent matched 'ao-gone-1'"]
    assert wake.pointer_mark(QUEUE).exists()


def test_pointer_kept_when_herdr_is_unreachable() -> None:
    _deskless_pointer(age=3600)
    _ = message_delivery.flush_pointers(herdr=_herdr(1))
    assert wake.pointer_mark(QUEUE).exists()


def test_ambiguous_or_broken_inventory_keeps_pointer() -> None:
    _deskless_pointer(age=3600)
    for raw in (
        "{}",
        '{"result":{"agents":[{"name":"ao-gone-1"},{"name":"ao-gone-1"}]}}',
    ):
        assert not pointer_retire.retire_gone_workers(
            lambda _, raw=raw: CommandResult(0, raw)
        )
    assert wake.pointer_mark(QUEUE).exists()


def test_pointer_renewed_during_inventory_is_preserved() -> None:
    _deskless_pointer(age=3600)

    def runner(_args: object) -> CommandResult:
        wake.pointer_mark(QUEUE).touch()
        return CommandResult(0, '{"result":{"agents":[]}}')

    assert not pointer_retire.retire_gone_workers(runner)
    assert wake.pointer_mark(QUEUE).exists()
