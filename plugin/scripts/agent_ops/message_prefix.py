from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_REDIRECTS = frozenset((">", ">>", "<", "<<", "<<<", ">&", "<&", "&>", "&>>", ">|"))


def strip_ticks(tokens: Sequence[str]) -> list[str]:
    words = list(tokens)
    if words and words[0].startswith("`"):
        words[0] = words[0][1:]
    if words and words[-1].endswith("`"):
        words[-1] = words[-1][:-1]
    return [word for word in words if word]


def strip_function(tokens: Sequence[str]) -> list[str]:
    words = list(tokens)
    start = 1 if words[:1] == ["function"] else 0
    if start >= len(words) or not words[start].isidentifier():
        return words
    posix = start + 1 < len(words) and words[start + 1] == "()"
    if start == 0 and not posix:
        return words
    index = start + 2 if posix else start + 1
    if index < len(words) and words[index] == "{":
        return words[index + 1 :]
    return words


def strip_redirects(tokens: Sequence[str]) -> list[str]:
    words = list(tokens)
    index = 0
    while True:
        nxt = _skip_redirect(words, index)
        if nxt < 0:
            return words[index:]
        index = nxt


def _skip_redirect(words: Sequence[str], index: int) -> int:
    cursor = index
    digit = cursor + 1 < len(words) and words[cursor].isdigit()
    if digit and words[cursor + 1] in _REDIRECTS:
        cursor += 1
    if cursor >= len(words) or words[cursor] not in _REDIRECTS:
        return -1
    cursor += 1
    if cursor < len(words) and words[cursor] not in _REDIRECTS:
        cursor += 1
    return cursor


def escape_at(line: str, index: int, quote: str) -> tuple[str, int] | None:
    if line[index] != "\\" or index + 1 >= len(line):
        return None
    if not quote and line[index + 1] in "\n\r":
        step = 3 if line.startswith("\r\n", index + 1) else 2
        return "", index + step
    return line[index : index + 2], index + 2


def var_expand(line: str, index: int, env: Mapping[str, str]) -> tuple[str, int] | None:
    if line.startswith("${", index):
        end = line.find("}", index + 2)
        if end < 0:
            return line[index], index + 1
        name, sep, default = line[index + 2 : end].partition(":-")
        value = env.get(name, "")
        return (default if sep and not value else value), end + 1
    if line[index] != "$" or index + 1 >= len(line):
        return None
    start = index + 1
    if not (line[start].isalpha() or line[start] == "_"):
        return None
    end = start + 1
    while end < len(line) and (line[end].isalnum() or line[end] == "_"):
        end += 1
    return env.get(line[start:end], ""), end
