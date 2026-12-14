from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions
from agent_ops import message_walky as walky
from agent_ops.message import text_field
from agent_ops.message_walky import pane_from_address

if TYPE_CHECKING:
    from agent_ops.commands import CommandResult
    from agent_ops.message import FollowupJob


def owner_division(target: str) -> str:
    return _named_division(target) or _dispatch_field(target, "division") or "oversee"


def dispatch_machine(target: str) -> str:
    """Return the recorded offload ``machine`` for ``target``, or empty if local/unknown."""
    machine = _dispatch_field(target, "machine")
    return "" if machine in {"", "local"} else machine


def _named_division(target: str) -> str:
    loaded = briefs.load_divisions()
    found = briefs.find_division(
        target.split(":", 1)[0], loaded
    ) or briefs.find_division(target, loaded)
    return "" if found is None else found.name


def _dispatch_field(target: str, field: str) -> str:
    keys = {target, pane_from_address(target)} - {""}
    for row in divisions.dispatch_records(divisions.state_path() / "dispatches"):
        names = {text_field(row.get("agent")), text_field(row.get("pane"))}
        if keys & names and (value := text_field(row.get(field))):
            return value
    return ""


def send_followup(job: FollowupJob, address: str) -> CommandResult:
    req = job.request
    sent = walky.send_walky(address, req.subject, req.body)
    if sent.returncode != 0 and "not sent: outside your space" in (
        sent.stderr or sent.stdout
    ):
        member, _, _ = address.partition("/")
        own = walky.who_self(req.collie or walky.collie_runner())
        if (
            member
            and own.startswith(f"{member}/")
            and pane_from_address(own) == os.environ.get("HERDR_PANE_ID")
            and divisions.lead_owns_pane(pane_from_address(address), job.herdr)
        ):
            return walky.send_walky(address, req.subject, req.body, outside=True)
    return sent
