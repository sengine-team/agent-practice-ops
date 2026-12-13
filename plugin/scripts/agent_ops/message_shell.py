from __future__ import annotations

import shlex
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

_SPLIT_CHARS = frozenset(";&|()\n\r")
_LEAD = frozenset(
    shlex.split(
        "! { } case coproc do done elif else esac fi for function if in select then time until while"
    )
)
_REDIRECTS = frozenset((">", ">>", "<", "<<", "<<<", ">&", "<&", "&>", "&>>", ">|"))
_WRAPPERS = frozenset(
    shlex.split("builtin command env exec ionice nice nohup setsid stdbuf sudo timeout")
)
_SHORT_VALUE = {
    "env": "Cau",
    "exec": "a",
    "ionice": "cnPu",
    "nice": "n",
    "stdbuf": "eio",
    "sudo": "cCdDghpRrtTuU",
    "timeout": "ks",
}
_LONG_VALUE = frozenset(
    shlex.split(
        "--adjustment --argv0 --chdir --class --classdata --env0-from --error --group "
        "--host --input --kill-after --output --pgid --pid --prompt --role --signal "
        "--uid --unset --user"
    )
)


def command_groups(command: str) -> list[list[str]]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n\r")
        lexer.commenters = ""
        lexer.whitespace = " \t"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = command.split()
    groups: list[list[str]] = [[]]
    for token in tokens:
        if token and set(token) <= _SPLIT_CHARS:
            groups.append([])
        else:
            groups[-1].append(token)
    return [group for group in groups if group]


def ready_command(tokens: Sequence[str]) -> list[str]:
    words = list(tokens)
    index = 0
    while index < len(words):
        nxt = _advance_prefix(words, index)
        if nxt == index:
            return words[index:]
        index = nxt
    return []


def _advance_prefix(words: Sequence[str], index: int) -> int:
    token = words[index]
    if token in _LEAD or _is_assignment(token):
        return index + 1
    redirect = _skip_redirect(words, index)
    if redirect > index:
        return redirect
    name = Path(token).name
    if name not in _WRAPPERS:
        return index
    nxt = _skip_flags(name, words, index + 1)
    if name == "timeout" and nxt < len(words) and not words[nxt].startswith("-"):
        return nxt + 1
    return nxt


def _is_assignment(token: str) -> bool:
    name, sep, _ = token.partition("=")
    return bool(sep) and name.isidentifier()


def _skip_redirect(words: Sequence[str], index: int) -> int:
    cursor = index + int(index + 1 < len(words) and words[index].isdigit())
    if cursor >= len(words) or words[cursor] not in _REDIRECTS:
        return index
    return min(len(words), cursor + 2)


def _skip_flags(name: str, words: Sequence[str], index: int) -> int:
    while index < len(words):
        token = words[index]
        if token == "--" or (token == "-" and name == "env"):
            return index + 1
        if token == "-" or not token.startswith("-"):
            return index
        index += 1 + int(_needs_value(name, token) and index + 1 < len(words))
    return index


def _needs_value(name: str, token: str) -> bool:
    if "=" in token:
        return False
    if token.startswith("--"):
        return token in _LONG_VALUE
    shorts = _SHORT_VALUE.get(name, "")
    body = token[1:]
    pos = next((offset for offset, char in enumerate(body, 1) if char in shorts), 0)
    return pos == len(body) > 0
