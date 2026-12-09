"""Once-only T0 delivery of queued handoffs to standing division leaders."""

from __future__ import annotations

import time

from agent_ops import divisions, handoffs
from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import walky_target_address


def _leader_address(collie: Runner, target_agent: str, target_label: str = "") -> str:
    who = collie(["walky", "who", "--all", "--json"])
    if who.returncode != 0:
        return ""
    names = frozenset(n for n in (target_agent, target_label) if n)
    return walky_target_address(who.stdout, names, target_label)


def _deliver_group(
    div_name: str,
    pending: list[handoffs.Handoff],
    collie: Runner,
    ops_runner: Runner,
) -> bool:
    loaded = divisions.load_divisions()
    div = loaded.get(div_name)
    target_div = div if div is not None else div_name
    target_agent = divisions.agent_name(target_div)
    target_label = divisions.workspace_label(target_div)
    addr = _leader_address(collie, target_agent, target_label)
    if not addr:
        _ = ops_runner(["oversee", div_name])
        addr = _leader_address(collie, target_agent, target_label)
    if not addr:
        return False
    lines = [
        f"New handoff(s) queued for division `{div_name}` "
        "(mark finished with `agent-ops handoff done <id>`):"
    ]
    lines.extend(
        f"- {h.id}: **{h.title}** — {h.message}"
        + (f" [repo: {h.repo}]" if h.repo else "")
        for h in pending
    )
    res = collie(
        [
            "walky",
            "send",
            addr,
            "--outside",
            "--wake",
            "--subject",
            "handoff",
            "\n".join(lines),
        ]
    )
    return res.returncode == 0


def _mark_delivered(
    div_name: str, done_ids: set[str], moment: float
) -> list[handoffs.Handoff]:
    path = handoffs.division_file(div_name)
    updated: list[handoffs.Handoff] = []
    marked_list: list[handoffs.Handoff] = []
    for entry in handoffs.read_handoffs(path):
        if entry.id in done_ids:
            marked = handoffs.Handoff(
                entry.id,
                entry.division,
                entry.title,
                entry.message,
                entry.created,
                entry.repo,
                delivered=moment,
                done=entry.done,
            )
            updated.append(marked)
            marked_list.append(marked)
        else:
            updated.append(entry)
    handoffs.write_handoffs(path, updated)
    return marked_list


def deliver_pending(
    *,
    division: str | None = None,
    now: float | None = None,
    collie: Runner | None = None,
    ops_runner: Runner | None = None,
) -> tuple[list[handoffs.Handoff], list[str]]:
    """Deliver all undelivered handoffs under per-division lock; return (sent, failed)."""
    moment = time.time() if now is None else now
    collie_cmd = make_runner("collie") if collie is None else collie
    ops_cmd = make_runner("agent-ops") if ops_runner is None else ops_runner
    folder = handoffs.handoffs_dir()
    if not folder.is_dir():
        return [], []
    delivered: list[handoffs.Handoff] = []
    failed: list[str] = []
    for path in sorted(folder.glob("*.json")):
        with divisions.file_lock(path):
            items = handoffs.read_handoffs(path)
            pending = [
                h
                for h in items
                if h.done is None
                and h.delivered is None
                and (not division or h.division == division)
            ]
            if not pending:
                continue
            div_name = pending[0].division
            if _deliver_group(div_name, pending, collie_cmd, ops_cmd):
                delivered.extend(
                    _mark_delivered(div_name, {h.id for h in pending}, moment)
                )
            else:
                failed.append(div_name)
    return delivered, failed
