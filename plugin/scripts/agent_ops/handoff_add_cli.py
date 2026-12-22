"""Handoff add cli."""

from __future__ import annotations

import os
import sys
from functools import partial
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    handoff_reminders,
    handoff_rollout,
    handoffs,
)
from agent_ops import handoffs_deliver as _deliver
from agent_ops.declare import parse_short
from agent_ops.handoff_identity import (
    valid_handoff_division,
)

if TYPE_CHECKING:
    import argparse

from agent_ops.handoff_ready_cli import fail


def out(text: str) -> None:
    _ = sys.stdout.write(f"{text}\n")


def _check_rollout_target(hosts: tuple[str, ...], inbox: bool, raw: str) -> None:
    if hosts and (inbox or (raw == "oversee" and handoffs.mode() == "inbox")):
        raise handoff_rollout.RolloutError(
            "A rollout needs a work handoff, not an inbox notice."
        )


def cmd_add(
    args: argparse.Namespace,
    moment: float,
    refile: handoffs.Refile | None = None,
    check_notice: _deliver.CheckNotice | None = None,
) -> int:
    raw, inbox = str(args.division).strip(), bool(args.inbox)
    after, length = str(args.after).strip(), str(args.run_length).strip()
    if denied := divisions.require_orchestrator(os.environ, allow_chat=True):
        return fail(denied)
    if not valid_handoff_division(raw, inbox=inbox):
        return fail(f"Unknown division {raw!r}.", 2)
    if after and (inbox or handoffs.find_handoff(after) is None):
        return fail(
            "--after requires an existing handoff ID in the scheduled delivery queue."
        )
    if length:
        try:
            _ = parse_short(f"{length} standing order", moment)
        except ValueError as exc:
            return fail(f"--run {length!r}: {exc}", 2)
    hosts = handoff_rollout.hosts(getattr(args, "live_host", []))
    checks = handoff_rollout.hosts(getattr(args, "live_check", []))
    if checks and not hosts:
        return fail("--live-check requires --live-host.", 2)
    _check_rollout_target(hosts, inbox, raw)
    inp = handoffs.HandoffInput(
        raw,
        str(args.title),
        str(args.message),
        str(args.repo),
        length,
        inbox,
        after,
        handoffs.resolve_priority(args),
        live_hosts=hosts,
        live_checks=checks,
    )
    created = handoffs.add_handoff(
        inp,
        now=moment,
        receipt=str(args.receipt).strip(),
        refile=None if getattr(args, "no_dedupe", False) else refile,
    )
    order = f" (standing order, {length} runs)" if length else ""
    prio = handoffs.priority_suffix(created.priority)
    out(f"Queued {created.id}{prio} -> {created.division}: {created.title}{order}")
    return handoff_reminders.deliver_chat(
        created, partial(_deliver.deliver_pending, check_notice), moment
    )
