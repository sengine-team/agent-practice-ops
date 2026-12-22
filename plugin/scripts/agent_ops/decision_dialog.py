"""Identify visible dialogs without retaining terminal text."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops.herdr_trust import is_folder_trust_prompt

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from agent_ops.jsontypes import JsonObject

type DialogKind = Literal["trust", "hook", "auth", "question", "failure", "unknown"]
type SourceState = Literal["current", "stale", "unavailable"]


def field(row: Mapping[str, object], name: str) -> str:
    value = row.get(name)
    return value if isinstance(value, str) else ""


def shows_queued_question_footer(screen: str) -> bool:
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    # The collapsed card exposes a count. Its composer footer distinguishes it from an open dialog.
    return (
        lines[-6:-2]
        == [
            "• Queued follow-up inputs",
            "? 1 question",
            "shift+← to answer",
            "\u203a Ask Codex to do anything",
        ]
        and " · " in lines[-2]
        and lines[-1] == "← for agents · ? for shortcuts"
    )


def is_desk_question(row: JsonObject, dialog: Dialog, screen: str) -> bool:
    return dialog.kind == "question" or (
        row.get("agent") == "codex" and shows_queued_question_footer(screen)
    )


def classify(screen: str, host: str) -> DialogKind:
    text = " ".join(screen.lower().split())
    if is_folder_trust_prompt(screen, host):
        return "trust"
    if any(
        term in text
        for term in (
            "trust all and continue",
            "continue without trusting",
            "modified since last trusted",
            "review hooks",
        )
    ):
        return "hook"
    if any(
        term in text
        for term in (
            "sign in to continue",
            "authentication required",
            "enter your api key",
            "login required",
            "oauth authorization",
        )
    ):
        return "auth"
    if any(
        term in text
        for term in (
            "would you like to run",
            "do you want to proceed?",
            "requesting permission",
            "permission denied",
            "fatal error",
            "failed to start",
        )
    ):
        return "failure"
    if any(
        term in text
        for term in (
            "enter to select",
            "submit answers",
            "esc to cancel",
            "choose an option",
        )
    ):
        return "question"
    return "unknown"


@dataclass(frozen=True)
class Dialog:
    id: str
    pane: str
    agent: str
    division: str
    kind: DialogKind
    semantic_key: str


def identify(row: JsonObject, owner: str, screen: str) -> Dialog:
    pane, agent = field(row, "pane_id"), field(row, "name")
    kind = classify(screen, field(row, "agent"))
    normalized = " ".join(screen.replace("\u276f", "").replace("\u203a", "").split())
    source = (owner, pane, row.get("terminal_id"), row.get("agent_session"))
    revision = (*source, row.get("revision"), normalized)
    digest = hashlib.sha256(repr(revision).encode()).hexdigest()
    semantic_key = (
        hashlib.sha256(repr((*source, normalized)).encode()).hexdigest()
        if kind == "question"
        else ""
    )
    return Dialog(f"q-{digest[:24]}", pane, agent, owner, kind, semantic_key)


def source_state(
    row: JsonObject, observed: Collection[str], dialogs: Collection[Dialog]
) -> SourceState:
    """Whether the recorded revision still shows; an unread pane is unavailable."""
    pane = field(row, "pane")
    if pane not in observed:
        return "unavailable"
    revision = field(row, "revision_id") or field(row, "id")
    shown = any(d.pane == pane and d.id == revision for d in dialogs)
    return "current" if shown else "stale"
