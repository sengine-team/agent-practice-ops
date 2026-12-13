from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import briefs
from agent_ops.jsontypes import loads_object
from agent_ops.message import text_field
from agent_ops.message_walky import pane_from_address

if TYPE_CHECKING:
    from pathlib import Path

_EMPTY_PROMPTS = frozenset({"", "ask codex to do anything"})
_PROMPT_MARKS = frozenset({"\u276f", "\u276d", "\u203a", ">"})
_PRIMARY_PROMPTS = frozenset({"\u276f", "\u276d", "\u203a"})


def _composer_index(lines: list[str]) -> int:
    found = [-1, -1]
    for index, stripped in enumerate(lines):
        if stripped[:1] in _PRIMARY_PROMPTS:
            found[0] = index
        elif stripped[:1] in _PROMPT_MARKS:
            found[1] = index
    return found[0] if found[0] >= 0 else found[1]


def _clean_lines(screen: str) -> list[str]:
    return [line.strip().strip("│").strip() for line in screen.splitlines()]


def composer_known(screen: str) -> bool:
    return _composer_index(_clean_lines(screen)) >= 0


def draft_in_composer(screen: str) -> bool:
    lines = _clean_lines(screen)
    index = _composer_index(lines)
    if index < 0:
        return True
    parts = [lines[index][1:].strip()]
    for line in lines[index + 1 :]:
        if not line or line.startswith("╰") or set(line) <= set("─-╭╰│╮╯═"):
            break
        parts.append(line)
    return " ".join(parts).strip().lower() not in _EMPTY_PROMPTS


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
    folder = briefs.state_path() / "dispatches"
    if not folder.is_dir():
        return ""
    pane = pane_from_address(target)
    return next(
        (
            v
            for p in sorted(folder.glob("*.json"), reverse=True)
            if (v := _record_field(p, target, pane, field))
        ),
        "",
    )


def _record_field(path: Path, target: str, pane: str, field: str) -> str:
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return ""
    if raw is None:
        return ""
    names = {text_field(raw.get("agent")), text_field(raw.get("pane"))}
    value = text_field(raw.get(field))
    matched = target in names or (bool(pane) and pane in names)
    return value if value and matched else ""
