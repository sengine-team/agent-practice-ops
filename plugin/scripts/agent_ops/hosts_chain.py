"""Shell command checks for git saves, drain chains, and commit detection."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.hosts_report import GIT_READS

if TYPE_CHECKING:
    from collections.abc import Sequence

SHELL_PUNCTUATION = frozenset("();<>|&")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")

_CHAIN_JOINERS = frozenset({";", "&&", "||"})
_GIT_SAVES = frozenset({"add", "commit"})
_CHAIN_BANNED_WORDS = frozenset({"-C", "-c"})
_CHAIN_BANNED_PREFIXES = ("--git-dir", "--work-tree", "--namespace", "--output")
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


def split_lines(command: str) -> str | None:
    """``command`` with each newline outside quotes turned into ``;``."""
    if any(ch in command for ch in "\\$`\r"):
        return None
    out: list[str] = []
    quote = ""
    for ch in command:
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "\n":
            ch = ";"
        out.append(ch)
    return None if quote else "".join(out)


def shell_words(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _chain_parts(command: str) -> list[list[str]] | None:
    """The commands of a chain joined by ``;``, ``&&``, ``||`` or newlines."""
    text = split_lines(command)
    if text is None:
        return None
    try:
        words = shell_words(text)
    except ValueError:
        return None
    parts: list[list[str]] = [[]]
    for word in words:
        if set(word) <= SHELL_PUNCTUATION:
            if word not in _CHAIN_JOINERS or not parts[-1]:
                return None
            parts.append([])
        else:
            parts[-1].append(word)
    return None if not parts[-1] else parts


def _drain_part_ok(words: Sequence[str], *, may_save: bool) -> bool:
    """Whether one chain part is read-only git, a git save, or a release."""
    if words[0] == "git":
        allowed = GIT_READS | _GIT_SAVES if may_save else GIT_READS
        return (
            len(words) >= 2
            and words[1] in allowed
            and not any(
                word in _CHAIN_BANNED_WORDS or word.startswith(_CHAIN_BANNED_PREFIXES)
                for word in words[2:]
            )
        )
    return (
        len(words) == 2 and Path(words[0]).name == "agent-ops" and words[1] == "release"
    )


def drain_chain(command: str, *, may_save: bool) -> bool:
    """Whether a shell command is a chain of drain commands. Unsure means no."""
    parts = _chain_parts(command)
    return parts is not None and all(
        _drain_part_ok(part, may_save=may_save) for part in parts
    )


def git_subcommand(words: Sequence[str]) -> str:
    """The subcommand of ``git [options] <subcommand> ...``; empty if none."""
    rest = iter(words)
    for word in rest:
        if word in _GIT_VALUE_OPTIONS:
            _ = next(rest, None)
        elif not word.startswith("-"):
            return word
    return ""


def _segment_commits(segment: Sequence[str]) -> bool:
    trimmed = list(segment)
    while trimmed and ASSIGNMENT.fullmatch(trimmed[0]):
        trimmed.pop(0)
    return (
        bool(trimmed)
        and Path(trimmed[0].lstrip("`")).name == "git"
        and git_subcommand(trimmed[1:]) == "commit"
    )


def commits(command: str) -> bool:
    """Whether a shell command runs ``git commit``. Unsure means yes."""
    if "commit" not in command:
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError:
        return "git" in command
    segment: list[str] = []
    for word in [*words, ";"]:
        if word and set(word) <= SHELL_PUNCTUATION:
            if _segment_commits(segment):
                return True
            segment = []
        elif " " in word.strip() and commits(word):
            return True
        else:
            segment.append(word)
    return False
