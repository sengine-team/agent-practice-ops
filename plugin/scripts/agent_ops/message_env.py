from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

_ENV_LONG = shlex.split(
    "--argv0 --block-signal --chdir --debug --default-signal --env0-from --help "
    "--ignore-environment --ignore-signal --list-signal-handling --null "
    "--split-string --unset --version"
)
_ENV_LONG_VALUE = frozenset(
    {"--argv0", "--chdir", "--env0-from", "--split-string", "--unset"}
)
_ENV_SHORT_VALUE = frozenset({"C", "S", "a", "u"})


def skip_env(words: Sequence[str], index: int) -> tuple[int, str]:
    while index < len(words):
        token = words[index]
        if token == "--":
            return _after_dd(words, index + 1), ""
        if token == "-":
            return index + 1, ""
        if not token.startswith("-"):
            return index, ""
        index += 1
        canon = _canonical_long(token)
        value, consumed = _option_value(canon, words, index)
        if consumed:
            index += 1
        if _is_split(canon) and value:
            return index, value
    return index, ""


def _after_dd(words: Sequence[str], index: int) -> int:
    if index < len(words) and words[index] == "-":
        return index + 1
    return index


def _canonical_long(token: str) -> str:
    name, sep, value = token.partition("=")
    if not name.startswith("--") or name == "--":
        return token
    matches = [option for option in _ENV_LONG if option.startswith(name)]
    if len(matches) != 1:
        return token
    if sep:
        return matches[0] + "=" + value
    return matches[0]


def _option_value(token: str, words: Sequence[str], index: int) -> tuple[str, bool]:
    if "=" in token:
        return token.split("=", 1)[1], False
    letter = _short_value_letter(token)
    if letter:
        attached = token[1:].split(letter, 1)[1]
        if attached:
            return attached, False
        if index < len(words):
            return words[index], True
        return "", False
    if token in _ENV_LONG_VALUE and index < len(words):
        return words[index], True
    return "", False


def _short_value_letter(token: str) -> str:
    if token.startswith("--") or token == "-" or not token.startswith("-"):
        return ""
    for character in token[1:]:
        if character in _ENV_SHORT_VALUE:
            return character
    return ""


def _is_split(token: str) -> bool:
    if token.split("=", 1)[0] == "--split-string":
        return True
    return _short_value_letter(token) == "S"


def subst_end(text: str, index: int) -> int:
    if text[index] == "`":
        found = text.find("`", index + 1)
        return len(text) if found < 0 else found + 1
    if text.startswith("${", index):
        found = text.find("}", index + 2)
        return len(text) if found < 0 else found + 1
    if not text.startswith("$(", index):
        return index
    depth = 1
    cursor = index + 2
    quote = ""
    while cursor < len(text) and depth:
        cursor, depth, quote = _subst_step(text, cursor, depth, quote)
    return cursor


def _subst_step(text: str, cursor: int, depth: int, quote: str) -> tuple[int, int, str]:
    char = text[cursor]
    if quote:
        return cursor + 1, depth, "" if char == quote else quote
    if char in {"'", '"'}:
        return cursor + 1, depth, char
    if text.startswith("$(", cursor):
        return cursor + 2, depth + 1, quote
    if char == "(":
        return cursor + 1, depth + 1, quote
    if char == ")":
        return cursor + 1, depth - 1, quote
    return cursor + 1, depth, quote
