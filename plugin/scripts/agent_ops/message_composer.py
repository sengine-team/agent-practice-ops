from __future__ import annotations

import os
from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from agent_ops import briefs, divisions
from agent_ops import message as _msg
from agent_ops import message_receipt_parse as _parse
from agent_ops import message_walky as walky
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.message import text_field
from agent_ops.message_walky import pane_from_address

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.message import DeliveryRequest, FollowupJob, MessageResult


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
    for row in _dispatch_matches(target):
        if value := text_field(row.get(field)):
            return value
    return ""


def _dispatch_matches(target: str, root: Path | None = None) -> Iterator[JsonObject]:
    keys = {target.removeprefix("herdr:"), pane_from_address(target)} - {""}
    folder = (root or divisions.state_path()) / "dispatches"
    for row in divisions.dispatch_records(folder):
        if keys & {text_field(row.get("agent")), text_field(row.get("pane"))}:
            yield row


def dispatch_target(
    target: str, herdr: Runner, root: Path | None
) -> tuple[JsonObject, Runner, str] | Literal[False] | None:
    """Resolve a recorded dispatch, or return False when its destination is uncertain."""
    machines = _parse.offload_herdr_machines()
    prefix, sep, _ = target.partition("/")
    explicit = _parse.match_machine(prefix, machines) if sep else ""
    matches = [
        row
        for row in _dispatch_matches(target, root)
        if not explicit
        or _parse.match_machine(text_field(row.get("machine")), machines) == explicit
    ]
    if len(matches) != 1:
        return False if matches else None
    (row,) = matches
    machine = text_field(row.get("machine"))
    if not text_field(row.get("pane")):
        return False
    if machine in {"", "local"}:
        return row, herdr, ""
    if remote := _parse.match_machine(machine, machines):
        return row, _parse.bind_machine(herdr, remote), remote
    return False


def pane_absent(herdr: Runner, pane: str) -> bool:
    reply = herdr(["pane", "list"])
    raw = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    panes = result.get("panes") if isinstance(result, JsonObject) else None
    return is_list(panes) and all(
        isinstance(row, JsonObject)
        and isinstance(row.get("pane_id"), str)
        and row["pane_id"] != pane
        for row in panes
    )


def target_gone(
    req: DeliveryRequest, row: JsonObject, dispatch_id: str, root: Path | None
) -> MessageResult:
    notice = briefs.BriefInput(
        text_field(row.get("division")) or owner_division(req.target),
        f"Message for closed dispatch {dispatch_id}",
        f"{_msg.tagged_subject(req.subject, req.priority)}\n\n{req.body}",
        severity="blocker" if req.priority == "urgent" else "info",
        repo=text_field(row.get("repo")),
    )
    brief = briefs.add_brief(notice, state_dir=root, merge_open=_append_message)
    if not brief.wakes_desk:
        _ = briefs.wake_brief(brief, force=True)
    detail = f"Target {req.target} is gone. Continue dispatch {dispatch_id}. Message filed in brief {brief.id}."
    spec = _msg.FailureSpec(detail, status="target-gone")
    return replace(
        _msg.failure(req.target, req.kind, spec), route="brief", brief_id=brief.id
    )


def _append_message(old: briefs.Brief, new: briefs.Brief) -> briefs.Brief | None:
    if replace(old, id=new.id, created=new.created, summary=new.summary) != new:
        return None
    entries = old.summary.split("\n\n---\n\n")
    if new.summary in entries:
        return old
    return replace(old, summary="\n\n---\n\n".join((*entries, new.summary)))


def send_followup(job: FollowupJob, address: str) -> CommandResult:
    req = job.request
    subj = _msg.tagged_subject(req.subject, req.priority)
    sent = walky.send_walky(address, subj, req.body)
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
            return walky.send_walky(address, subj, req.body, outside=True)
    return sent
