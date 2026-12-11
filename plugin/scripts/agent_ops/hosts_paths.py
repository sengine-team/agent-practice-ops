"""Shell command literal path extraction."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.hosts_chain import ASSIGNMENT, SHELL_PUNCTUATION, split_lines

if TYPE_CHECKING:
    from collections.abc import Sequence


def _argument_paths(word: str, cwd: Path) -> list[str]:
    if not word or set(word) <= SHELL_PUNCTUATION:
        return []
    if "=" in word and (word.startswith("-") or ASSIGNMENT.fullmatch(word)):
        word = word.split("=", 1)[1]
    return [str(cwd / word)]


def _nested_shell_paths(args: list[str], cwd: Path) -> list[str]:
    if Path(args[0]).name not in {"sh", "bash", "dash", "zsh"}:
        return []
    index = next(
        (
            i + 1
            for i, opt in enumerate(args[1:-1], 1)
            if opt.startswith("-") and "c" in opt
        ),
        None,
    )
    if index is None:
        return []
    return [str(cwd / path) for path in shell_paths(args.pop(index))]


def _literal_paths(words: Sequence[str], cwd: Path) -> list[str]:
    """Interpret literal directory changes in git and nested shell commands."""
    if not words:
        return []
    args = list(words)
    while args[:2] == ["git", "-C"] and len(args) >= 3:
        cwd /= args[2]
        del args[1:3]
    nested = _nested_shell_paths(args, cwd)
    return nested + [path for word in args for path in _argument_paths(word, cwd)]


def _shell_segments(command: str) -> list[tuple[list[str], str]]:
    lexer = shlex.shlex(
        split_lines(command) or command, posix=True, punctuation_chars=True
    )
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        words = command.split()
    segments: list[tuple[list[str], str]] = []
    segment: list[str] = []
    for word in [*words, ";"]:
        if word and set(word) <= set(";&|()"):
            segments.append((segment, word))
            segment = []
        else:
            segment.append(word)
    return segments


def _advance_subshell(separator: str, cwd: Path, parents: list[Path]) -> Path:
    for ch in separator:
        if ch == "(":
            parents.append(cwd)
        elif ch == ")" and parents:
            cwd = parents.pop()
    return cwd


def shell_paths(command: str) -> list[str]:
    """Find literal shell paths, including redirects, assignments and option values."""
    cwd = Path()
    parents: list[Path] = []
    paths: list[str] = []
    for args, separator in _shell_segments(command):
        paths.extend(_literal_paths(args, cwd))
        if args[:1] == ["cd"] and len(args) >= 2:
            cwd /= args[-1]
        cwd = _advance_subshell(separator, cwd, parents)
    return paths
