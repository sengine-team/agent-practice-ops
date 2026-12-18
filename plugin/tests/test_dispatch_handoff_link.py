from __future__ import annotations

from agent_ops import handoffs


def _handoff() -> handoffs.Handoff:
    return handoffs.add_handoff(
        handoffs.HandoffInput(division="pd", title="Fix it", message="Fix the thing"),
        now=1_000.0,
    )


def test_dispatch_links_handoffs_named_in_its_task() -> None:
    item = _handoff()
    task = f"Handoff {item.id} (read full text): fix it. See also h-20990101-0000-ffff."
    assert handoffs.link_task_handoffs(task, "d-20261218-1512-e132") == (item.id,)
    stored = next(h for h in handoffs.list_handoffs() if h.id == item.id)
    assert stored.runs == ("d-20261218-1512-e132",)
    assert handoffs.link_task_handoffs(task, "d-20261218-1512-e132") == (item.id,)
    stored = next(h for h in handoffs.list_handoffs() if h.id == item.id)
    assert stored.runs == ("d-20261218-1512-e132",)


def test_dispatch_without_an_id_links_nothing() -> None:
    item = _handoff()
    assert handoffs.link_task_handoffs(f"Handoff {item.id}", "") == ()
