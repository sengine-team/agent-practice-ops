"""Read a pane's composer, and judge whether a typed pointer started a turn."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, override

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
        _AGY_AUTO_MODE_PLACEHOLDER,
        _AGY_SHIFT_TAB_PLACEHOLDER,
        f"{_AGY_AUTO_MODE_PLACEHOLDER} {_AGY_SHIFT_TAB_PLACEHOLDER}",
    }
)
_PROMPT_MARKS = frozenset({"\u276f", "\u276d", "\u203a", ">"})
_PRIMARY_PROMPTS = frozenset({"\u276f", "\u276d", "\u203a"})


def composer_index(lines: list[str]) -> int:
    found = [-1, -1]
    for index, stripped in enumerate(lines):
        if stripped[:1] in _PRIMARY_PROMPTS:
            found[0] = index
        elif stripped[:1] in _PROMPT_MARKS:
            found[1] = index
    return found[0] if found[0] >= 0 else found[1]


def clean_lines(screen: str) -> list[str]:
    return [line.strip().strip("│").strip() for line in screen.splitlines()]


def composer_known(screen: str) -> bool:
    return composer_index(clean_lines(screen)) >= 0


def draft_in_composer(screen: str) -> bool:
    lines = clean_lines(_AGY_STATUS_FOOTER.sub("", screen))
    index = composer_index(lines)
    if index < 0:
        return True
    parts = [lines[index][1:].strip()]
    for line in lines[index + 1 :]:
        if not line or line.startswith("╰") or set(line) <= set("─-╭╰│╮╯═"):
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
    return bool(marker) and (not payload or typed == "".join(payload.split()))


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


def _history_count(screen: str, text: str) -> int:
    """Count ``text`` above the composer, ignoring how the pane wrapped it."""
    lines = clean_lines(screen)
    history = "".join("".join(lines[: max(composer_index(lines), 0)]).split())
    return history.count("".join(text.split()))


def _field(agent: Mapping[str, object], key: str) -> str:
    return str(agent.get(key, "")).lower()


def typing_before(
    ids: tuple[str, ...],
    text: str,
    pane: tuple[Mapping[str, object], str],
    *,
    prior: Typing | None,
    now: float,
) -> Typing:
    """Record ``pane`` (its agent and screen) before one more send of ``text``."""
    agent, screen = pane
    return Typing(
        " ".join(ids),
        text,
        prior.sends + 1 if prior else 1,
        prior.first if prior else now,
        _field(agent, "agent_status"),
        _field(agent, "state_change_seq"),
        _field(agent, "completion_seq"),
        _history_count(screen, text),
    )


def _turned(typing: Typing, agent: Mapping[str, object]) -> bool:
    if _field(agent, "agent_status") == "working":
        return True
    if _field(agent, "completion_seq") != typing.completion_seq:
        return True
    # Focusing a finished pane turns done into idle without starting anything.
    viewed = (typing.status, _field(agent, "agent_status")) == ("done", "idle")
    return not viewed and _field(agent, "state_change_seq") != typing.state_seq


def turn_started(
    typing: Typing, agent: Mapping[str, object] | None, screen: Output
) -> bool:
    """Whether the pointer left the composer and a turn took it."""
    if screen.returncode != 0 or draft_in_composer(screen.stdout):
        return False
    if agent is not None and _turned(typing, agent):
        return True
    return _history_count(screen.stdout, typing.text) > typing.history


class _Fields(dict[str, object]):
    @override
    def __repr__(self) -> str:
        return f"_Fields({super().__repr__()})"


def _number(raw: object) -> float:
    return float(raw) if isinstance(raw, (int, float)) else 0.0


def load_typing(path: Path) -> Typing | None:
    try:
        row: object = json.loads(path.read_text(encoding="utf-8"), object_hook=_Fields)
    except (OSError, ValueError):
        return None
    if not isinstance(row, _Fields) or not row.get("text"):
        return None
    return Typing(
        str(row.get("ids", "")),
        str(row.get("text", "")),
        int(_number(row.get("sends"))),
        _number(row.get("first")),
        str(row.get("status", "")),
        str(row.get("state_seq", "")),
        str(row.get("completion_seq", "")),
        int(_number(row.get("history"))),
    )


def save_typing(path: Path, typing: Typing | None) -> None:
    """Write ``typing`` beside its mark, or remove it when there is none."""
    if typing is None:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name(f".{path.name}.tmp")
    _ = tmp.write_text(json.dumps(asdict(typing)), encoding="utf-8")
    _ = tmp.replace(path)
