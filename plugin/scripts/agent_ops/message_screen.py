"""Read a pane's composer, and judge whether a typed pointer started a turn."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from operator import itemgetter
from typing import TYPE_CHECKING, final

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path
    from typing import Protocol

    class Output(Protocol):
        @property
        def returncode(self) -> int: ...
        @property
        def stdout(self) -> str: ...


# Herdr's own AGENT_PROMPT_EFFECT_TIMEOUT_MS.
WAIT_SECONDS = 5.0
POLL_SECONDS = 0.25
SEND_LIMIT = 3

_AGY_AUTO_MODE_PLACEHOLDER = "auto mode: edits & safe commands auto-approved"
_AGY_SHIFT_TAB_PLACEHOLDER = "(shift+tab to cycle)"
_AGY_STATUS_FOOTER = re.compile(r"(?m)^\s*(?:│\s*)?⏵⏵ [^(]*\(shift\+tab to cycle\).*$")
_EMPTY_PROMPTS = frozenset(
    {
        "",
        "ask codex to do anything",
        "type a message\u2026",
        "type a message...",
        _AGY_AUTO_MODE_PLACEHOLDER,
        _AGY_SHIFT_TAB_PLACEHOLDER,
        f"{_AGY_AUTO_MODE_PLACEHOLDER} {_AGY_SHIFT_TAB_PLACEHOLDER}",
    }
)
_MARK_TIER = {"\u276f": 0, "\u276d": 0, "\u203a": 0, ">": 1}
_BOX_END = re.compile(r"^╰|^[─\-╭╰│╮╯═]*$")
_GROK_SIDEBAR = re.compile(r"(?m)^[ \t]*▏?[ \t]*\+ New Agent[ \t]*│")
_GROK_LEFT = re.compile(r"(?m)^Projects(?:[ \t]+\[\+\])?\n[\s\S]*?^Sessions$")


def _strip_grok_sidebar(screen: str) -> str:
    match = _GROK_SIDEBAR.search(screen)
    if match is None:
        return screen
    col = len(match[0]) - 1
    rows = screen.split("\n")
    aligned = re.search(rf"(?m)^(?![ \t]*$)(?!.{{{col}}}│)", screen) is None
    left = "\n".join(map(str.strip, map(itemgetter(slice(col)), rows)))
    return (
        "\n".join(map(itemgetter(slice(col + 1, None)), rows))
        if aligned and _GROK_LEFT.search(left)
        else screen
    )


def composer_index(lines: list[str]) -> int:
    last = {0: -1, 1: -1}
    for index, stripped in enumerate(lines):
        last[_MARK_TIER.get(stripped[:1], 2)] = index
    return last[0] if last[0] >= 0 else last[1]


def clean_lines(screen: str) -> list[str]:
    return [
        line.strip().strip("│").strip()
        for line in _strip_grok_sidebar(screen).splitlines()
    ]


def composer_known(screen: str) -> bool:
    return composer_index(clean_lines(screen)) >= 0


def draft_in_composer(screen: str) -> bool:
    lines = clean_lines(_AGY_STATUS_FOOTER.sub("", screen))
    index = composer_index(lines)
    if index < 0:
        return True
    parts = [lines[index][1:].strip()]
    for line in lines[index + 1 :]:
        if _BOX_END.match(line):
            break
        parts.append(line)
    text = " ".join(parts).strip().lower()
    return text not in _EMPTY_PROMPTS


_CLAUDE_QUEUE = "Queued \u00b7 ctrl+enter"


def claude_queued(screen: str, payload: str = "") -> bool:
    """Locate the visible queued entry, matching its text when supplied."""
    lines = clean_lines(screen)
    index = composer_index(lines)
    if index < 0 or lines[index][:1] not in ("\u276f", "\u276d"):
        return False
    queued, marker, _ = "\n".join(lines[index:]).partition("\n" + _CLAUDE_QUEUE)
    typed = "".join(queued[1:].split())
    return bool(marker) and "".join(payload.split()) in ("", typed)


def force_observed(screen: Output, payload: str, *, retry: bool = False) -> bool:
    if screen.returncode != 0:
        return False
    if claude_queued(screen.stdout):
        return claude_queued(screen.stdout, payload)
    return (
        composer_known(screen.stdout) if retry else not draft_in_composer(screen.stdout)
    )


@dataclass(frozen=True)
class Typing:
    """A pointer typed but not yet confirmed, with the pane as it was before."""

    ids: str
    text: str
    sends: int
    first: float
    status: str
    state_seq: str
    completion_seq: str
    history: int
    who: str
    background_working: bool = False


def _history_count(screen: str, text: str) -> int:
    """Count ``text`` above the composer, ignoring how the pane wrapped it."""
    lines = clean_lines(screen)
    history = "".join("".join(lines[: max(composer_index(lines), 0)]).split())
    return history.count("".join(text.split()))


def _field(agent: Mapping[str, object], key: str) -> str:
    return str(agent.get(key, "")).lower()


def _who(agent: Mapping[str, object]) -> str:
    """The pane and agent session, so another occupant is never mistaken."""
    pane, terminal = _field(agent, "pane_id"), _field(agent, "terminal_id")
    return f"{pane} {terminal} {_field(agent, 'agent_session')}"


def typing_before(
    ids: tuple[str, ...],
    text: str,
    pane: tuple[Mapping[str, object], str],
    *,
    prior: Typing | None,
    now: float,
) -> Typing:
    """Record ``pane`` (its agent and recent output) before one more send."""
    agent, recent = pane
    return Typing(
        " ".join(ids),
        text,
        prior.sends + 1 if prior else 1,
        # The alert clock runs on only while some of the same mail waits.
        prior.first if prior and set(ids) & set(prior.ids.split()) else now,
        _field(agent, "agent_status"),
        _field(agent, "state_change_seq"),
        _field(agent, "completion_seq"),
        _history_count(recent, text),
        _who(agent),
        agent.get("background_working") is True,
    )


_STILL_WORKING = frozenset(
    {
        ("working", False, False),
        ("working", False, True),
        ("working", True, True),
    }
)


def _turned(typing: Typing, agent: Mapping[str, object]) -> bool:
    status = _field(agent, "agent_status")
    state = (
        typing.status,
        typing.background_working,
        agent.get("background_working") is True,
    )
    if status == "working" and state not in _STILL_WORKING:
        return True
    if _field(agent, "completion_seq") != typing.completion_seq:
        return True
    # Focusing a finished pane turns done into idle without starting anything.
    viewed = (typing.status, status) == ("done", "idle")
    return not viewed and _field(agent, "state_change_seq") != typing.state_seq


def text_taken(typing: Typing, agent: Mapping[str, object], recent: Output) -> bool:
    """Whether the same session now shows the pointer in its history.

    This is the only proof accepted after the send's own wait.
    """
    newly = _history_count(recent.stdout, typing.text) > typing.history
    return newly and _who(agent) == typing.who


def turn_started(
    typing: Typing,
    agent: Mapping[str, object] | None,
    screen: Output,
    recent: Output,
) -> bool:
    """Whether, during the send's wait, a turn took the pointer."""
    if agent is None or screen.returncode != 0 or draft_in_composer(screen.stdout):
        return False
    turned = _turned(typing, agent) and _who(agent) == typing.who
    return turned or text_taken(typing, agent, recent)


def new_audience(
    prior: Typing, ids: tuple[str, ...], agent: Mapping[str, object]
) -> bool:
    """Whether the send cap starts again: unsent mail, or another session."""
    return bool(set(ids) - set(prior.ids.split())) or _who(agent) != prior.who


@final
class _Fields(dict[str, object]):
    pass


def load_typing(path: Path) -> Typing | None:
    try:
        row: object = json.loads(path.read_text(encoding="utf-8"), object_hook=_Fields)
        if not isinstance(row, _Fields) or not row.get("text"):
            return None
        return Typing(
            str(row.get("ids", "")),
            str(row["text"]),
            int(str(row.get("sends", 0))),
            float(str(row.get("first", 0))),
            str(row.get("status", "")),
            str(row.get("state_seq", "")),
            str(row.get("completion_seq", "")),
            int(str(row.get("history", 0))),
            str(row.get("who", "")),
            row.get("background_working") is True,
        )
    except (OSError, ValueError):
        return None


def save_typing(path: Path, typing: Typing | None) -> None:
    """Write ``typing`` beside its mark, or remove it when there is none."""
    if typing is None:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name(f".{path.name}.tmp")
    _ = tmp.write_text(json.dumps(asdict(typing)), encoding="utf-8")
    _ = tmp.replace(path)
