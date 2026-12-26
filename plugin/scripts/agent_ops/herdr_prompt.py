"""Verify initial worker prompt submission through Herdr's visible pane."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Literal

from agent_ops import grok_prompt
from agent_ops.commands import COMMAND_TIMEOUT
from agent_ops.herdr_launch import prompt_agent
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner

_TURN_MARKS = ("\u276f", "❭", "\u203a", ">")


def _composer(screen: str) -> tuple[str | None, str]:
    sections = re.split(r"(?m)^[ \t]*─{3,}.*$", screen)
    if len(sections) >= 3:
        box = "".join(sections[-2].split())
        if box[:1] in ("\u276f", "❭", ">"):
            return box[1:], "".join("".join(sections[:-2]).split())
    codex = re.search(
        r"(?m)^ *\u203a[ \t]*(?:Ask Codex to do anything)?[ \t]*\n(?:[ \t]*\n|\Z)(?=[^\u203a]*\Z)",
        screen,
    )
    if codex:
        return "", "".join(screen[: codex.start()].split())
    return None, ""


def _screen(herdr: Runner, name: str) -> str:
    read = herdr(["agent", "read", name, "--source", "visible"])
    return read.stdout if read.returncode == 0 else ""


def _working(herdr: Runner, name: str) -> bool:
    read = herdr(["agent", "get", name])
    raw = loads_object(read.stdout) if read.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    agent = result.get("agent") if isinstance(result, JsonObject) else None
    return isinstance(agent, JsonObject) and agent.get("agent_status") == "working"


def _observe(
    herdr: Runner, name: str, text: str, before: str
) -> Literal["submitted", "pending", "dropped", "unknown"]:
    unchanged = True
    box = None
    token = COMMAND_TIMEOUT.set(min(0.75, COMMAND_TIMEOUT.get()))
    try:
        for _ in range(5):
            time.sleep(0.5)
            screen = _screen(herdr, name)
            unchanged = unchanged and screen == before
            box, history = _composer(screen)
            if box == "" and (_has_turn(history, text) or _working(herdr, name)):
                return "submitted"
    finally:
        COMMAND_TIMEOUT.reset(token)
    if box == text:
        return "pending"
    return "dropped" if box == "" and unchanged else "unknown"


def _has_turn(history: str, text: str) -> bool:
    return any(mark + text in history for mark in _TURN_MARKS)


def prompt_dispatch(
    herdr: Runner, name: str, text: str, kind: str, *, recover: bool = False
) -> str:
    """Deliver an initial brief, verifying Claude, Antigravity, and Grok through their composers."""
    if kind == "grok":
        return grok_prompt.send(herdr, name, text, recover=recover)
    if kind not in ("claude", "agy") and not recover:
        return prompt_agent(herdr, name, text)
    before = _screen(herdr, name)
    box, history = _composer(before)
    expected = "".join(text.split())
    if box == "" and _has_turn(history, expected):
        return ""
    if recover and (box != "" or any(mark in history for mark in _TURN_MARKS)):
        return f"Agent {name}'s composer or history is not clear for recovery."
    if error := prompt_agent(herdr, name, text):
        return error
    state = _observe(herdr, name, expected, before)
    retry = ["agent", "prompt", name, text]
    if state == "pending":
        retry = ["agent", "send-keys", name, "enter"]
    if state in ("pending", "dropped") and herdr(retry).returncode == 0:
        state = _observe(herdr, name, expected, before)
    return "" if state == "submitted" else f"Could not verify brief delivery in {name}."
