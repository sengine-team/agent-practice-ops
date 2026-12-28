"""Turn-activity dataclasses and accumulator for determinism transcript parsing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

_MAX_PROMPT_CHARS = 400


@dataclass(frozen=True)
class TurnActivity:
    """One user/wake prompt and the tools/commands invoked in response."""

    prompt: str = ""
    tools: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    timestamp: float | None = None
    prompt_truncated: bool = False
    """True when the prompt hit the length cap, so its notice list is incomplete."""


@dataclass(frozen=True)
class SessionActivity:
    """Bounded turn-level activity extracted from one session transcript."""

    turns: tuple[TurnActivity, ...] = ()
    tools: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    truncated: bool = False


class TurnBuilder:
    """Accumulator grouping parsed transcript entries into user/wake turns."""

    def __init__(self) -> None:
        self._turns: list[TurnActivity] = []
        self._prompt: str = ""
        self._tools: list[str] = []
        self._commands: list[str] = []
        self._ts: float | None = None
        self._clipped: bool = False
        self._active: bool = False
        self._after_gap: bool = False
        self._truncated: bool = False

    def _reset_current(self) -> None:
        self._prompt = ""
        self._tools = []
        self._commands = []
        self._ts = None
        self._clipped = False
        self._active = False

    def mark_gap(self) -> None:
        """Drop incomplete trailing head turn and ignore orphaned tail tool fragments."""
        self._reset_current()
        self._after_gap = True
        self._truncated = True

    def start_turn(self, prompt: str, timestamp: float | None = None) -> None:
        self._after_gap = False
        full = prompt.strip()
        cleaned = full[:_MAX_PROMPT_CHARS]
        if (
            self._active
            and not self._tools
            and not self._commands
            and self._prompt == cleaned
        ):
            self._ts = self._ts if self._ts is not None else timestamp
            return
        self.finish_turn()
        self._prompt = cleaned
        self._clipped = len(full) > _MAX_PROMPT_CHARS
        self._ts = timestamp
        self._active = True

    def append_prompt(self, chunk: str, timestamp: float | None = None) -> None:
        if not chunk:
            return
        self._after_gap = False
        if self._tools or self._commands:
            self.finish_turn()
        self._active = True
        if self._ts is None and timestamp is not None:
            self._ts = timestamp
        piece = chunk.lstrip() if not self._prompt else chunk
        joined = self._prompt + piece
        self._clipped = self._clipped or len(joined) > _MAX_PROMPT_CHARS
        self._prompt = joined[:_MAX_PROMPT_CHARS]

    def add_tool(
        self,
        name: str,
        commands: Iterable[str] = (),
        timestamp: float | None = None,
    ) -> None:
        cleaned = name.strip()
        if not cleaned or self._after_gap:
            return
        self._active = True
        if timestamp is not None:
            self._ts = timestamp
        self._tools.append(cleaned)
        self._commands.extend(cmd for raw in commands if (cmd := raw.strip()))

    def finish_turn(self) -> None:
        if not self._active:
            return
        prompt = self._prompt.strip()
        if prompt or self._tools or self._commands:
            self._turns.append(
                TurnActivity(
                    prompt,
                    tuple(self._tools),
                    tuple(self._commands),
                    self._ts,
                    self._clipped,
                )
            )
        self._reset_current()

    def build(self) -> SessionActivity:
        self.finish_turn()
        tools = tuple(tool for turn in self._turns for tool in turn.tools)
        commands = tuple(cmd for turn in self._turns for cmd in turn.commands)
        return SessionActivity(tuple(self._turns), tools, commands, self._truncated)
