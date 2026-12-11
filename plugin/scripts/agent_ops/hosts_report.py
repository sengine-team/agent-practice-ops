"""Shell scanning and target-validation helpers for single-target report writes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

UNSAFE_SHELL = re.compile(r"[;&<>`\n\r]|\$\(")
GIT_READS = frozenset({"status", "log", "diff", "show"})

_REPORT_WRITERS = frozenset({"printf", "echo", "cat"})
_FD_NUMBER = re.compile(r"[0-9]+")
_LIVE_CHARS = frozenset("$`\\*?[{#;&|<()\n\r")


def _step_quoted(ch: str, quote: str, cur: list[str]) -> str | None:
    """Take one character inside ``quote``; return the quote now open."""
    if quote == "'":
        if ch == "'":
            return ""
    elif ch == '"':
        return ""
    elif ch in "$`\\":
        return None
    cur.append(ch)
    return quote


def _take_redirect(line: str, i: int, words: list[tuple[str, bool]]) -> int | None:
    if words and _FD_NUMBER.fullmatch(words[-1][0]):
        return None
    width = 2 if line.startswith(">>", i) else 1
    words.append((">" * width, True))
    return i + width


def _flush_word(words: list[tuple[str, bool]], cur: list[str], *, live: bool) -> None:
    if live or cur:
        words.append(("".join(cur), False))
    cur.clear()


def scan_words(line: str) -> list[tuple[str, bool]] | None:
    """Split one shell line into ``(text, is_redirect)`` words, or ``None``."""
    words: list[tuple[str, bool]] = []
    cur: list[str] = []
    live = False
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            stepped = _step_quoted(ch, quote, cur)
            if stepped is None:
                return None
            quote = stepped
            i += 1
        elif ch in _LIVE_CHARS:
            return None
        elif ch in "'\"":
            quote, live, i = ch, True, i + 1
        elif ch in " \t":
            _flush_word(words, cur, live=live)
            live, i = False, i + 1
        elif ch == ">":
            _flush_word(words, cur, live=live)
            live = False
            next_i = _take_redirect(line, i, words)
            if next_i is None:
                return None
            i = next_i
        else:
            cur.append(ch)
            live, i = True, i + 1
    if quote:
        return None
    _flush_word(words, cur, live=live)
    return words


def heredoc_ok(lines: list[str], tag: str, *, dash: bool) -> bool:
    """Whether the body ends with its delimiter line and nothing follows."""
    body = lines[1:]
    while body and not body[-1]:
        body.pop()
    ends = [
        n for n, text in enumerate(body) if (text.lstrip("\t") if dash else text) == tag
    ]
    return bool(ends) and ends[0] == len(body) - 1


def is_allowed_target(target: str, cwd: str, allow_paths: Sequence[str]) -> bool:
    """Whether ``target`` is exactly one of ``allow_paths``, with no tricks."""
    if not target or target.startswith("~"):
        return False
    path = Path(target)
    if not path.is_absolute():
        path = Path(cwd) / path
    if not path.is_absolute() or ".." in path.parts or not path.name:
        return False
    if path.is_symlink():
        return False
    parent = path.parent.resolve()
    return any(
        path.name == full.name and parent == full.parent.resolve()
        for full in (Path(allowed).expanduser() for allowed in allow_paths)
    )


def writer_allowed(name: str, args: Sequence[str], *, heredoc: bool) -> bool:
    """Whether the command word and its arguments may write a report."""
    if name == "cat":
        return heredoc and not args
    if name not in _REPORT_WRITERS or heredoc:
        return False
    return not (
        name == "echo" and any(re.fullmatch(r"-[a-zA-Z]*e[a-zA-Z]*", a) for a in args)
    )
