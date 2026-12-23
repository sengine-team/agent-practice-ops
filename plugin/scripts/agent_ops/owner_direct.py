"""Let an interactive agent session act on the owner's spoken direction.

This is an audit trail, not a security boundary: the quoted words are the
session's own claim. The record therefore names the session as the actor.

Claude Code, Codex, and Antigravity CLI sessions are accepted. Grok sets a
session ID in headless runs too and gives no sign that tells the two apart.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from agent_ops.owner_direct_hosts import claude_refusal, codex_refusal
from agent_ops.runs import (
    ENV_RUN_ID,
    calling_sessions,
    load_run,
    load_session,
    log_event,
    resolve_session,
    session_unreadable,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable, Mapping

    from agent_ops.jsontypes import JsonObject

OPTION = "--owner-said"
EVENT = "owner-directed"

# Says why the caller's pane is a standing desk or a worker, or "".
type DeskCheck = Callable[[Mapping[str, str]], str]


# Set in dispatched workers, unit workers, declared runs and standing desks.
_AUTOMATED_ENVS = (
    ENV_RUN_ID,
    "AGENT_RUNS_UNIT",
    "AGENT_OPS_DISPATCH_ID",
    "AGENT_RUNS_MODE",
    "AGENT_OPS_MODE",
    "AGENT_RUNS_DIVISION",
    "AGENT_OPS_DIVISION",
)


@dataclass(frozen=True)
class OwnerDirection:
    """The owner's words and the session that acted on them."""

    words: str
    session: str

    @property
    def actor(self) -> str:
        return f"session {self.session}"

    @property
    def note(self) -> str:
        return f'owner directed ({self.actor}): "{self.words}"'

    def fields(self) -> dict[str, str]:
        return {"owner_said": self.words, "session": self.session}


def record(
    direction: OwnerDirection | None, action: str, target: str, *, changed: bool = True
) -> None:
    """Log a directed action that changed something."""
    if direction is not None and changed:
        log_event(
            EVENT,
            action=action,
            target=target,
            by=direction.actor,
            **direction.fields(),
        )


class _Identified(Protocol):
    @property
    def id(self) -> str: ...


def record_all(
    direction: OwnerDirection | None, action: str, items: Iterable[_Identified]
) -> None:
    for item in items:
        record(direction, action, item.id)


def attribute(receipt: JsonObject, direction: OwnerDirection | None) -> None:
    """Name the session, never a desk or the owner, as a receipt's actor."""
    if direction is None:
        return
    receipt.update(by=direction.actor, **direction.fields())


def acting_caller(
    direction: OwnerDirection | None, tier: str, by: str
) -> tuple[str, str]:
    """A directed session is the actor, and is neither a lead nor staff."""
    return (tier, by) if direction is None else ("worker", direction.actor)


def annotate(
    direction: OwnerDirection | None, actor: str, note: str
) -> tuple[str, str]:
    """The actor and note a released record stores."""
    if direction is None:
        return actor, note
    return direction.actor, "; ".join(filter(None, (note, direction.note)))


def add_option(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument(
        OPTION,
        metavar="WORDS",
        help="the owner's words directing this; interactive sessions only",
    )


def _session_refusal(session: str) -> str:
    state = load_session(session)
    if state is None:
        unread = session_unreadable(session)
        return f"session {session} has an unreadable state file" if unread else ""
    if state.run_id is None:
        return ""
    run = load_run(state.run_id)
    if run is None or run.status != "ended":
        return f"the session is bound to run {state.run_id}"
    return ""


def _interactive_sessions(environ: Mapping[str, str]) -> list[str]:
    sessions = calling_sessions(environ)
    if agy := environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip():
        with contextlib.suppress(ValueError):
            sessions.append(resolve_session(agy))
    return sessions


def _automated(environ: Mapping[str, str], desk: DeskCheck) -> str:
    """Why this caller is not an interactive session, or ``""``."""
    if inside := [key for key in _AUTOMATED_ENVS if environ.get(key, "").strip()]:
        return f"{', '.join(inside)} is set"
    sessions = _interactive_sessions(environ)
    if not sessions:
        return "no Claude, Codex, or Antigravity session ID is set"
    if reason := claude_refusal(environ) or codex_refusal(environ):
        return reason
    for session in sessions:
        if refused := _session_refusal(session):
            return refused
    return desk(environ)


def direction(
    words: str | None, environ: Mapping[str, str], desk: DeskCheck
) -> OwnerDirection | None:
    """The owner direction for ``--owner-said``; None when the option was not given."""
    if words is None:
        return None
    if not words.strip():
        raise ValueError(f"{OPTION} needs the owner's words; they are blank.")
    if reason := _automated(environ, desk):
        raise ValueError(f"{OPTION} is only for an interactive session: {reason}.")
    return OwnerDirection(words.strip(), _interactive_sessions(environ)[0])


def hint(environ: Mapping[str, str], desk: DeskCheck) -> str:
    """A sentence naming the option, for refusals it can get past."""
    if _automated(environ, desk):
        return ""
    return f' If the owner told you to do this, pass {OPTION} "<their words>".'
