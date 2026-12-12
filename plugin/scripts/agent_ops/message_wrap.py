from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

_WRAP = (
    "builtin command exec ionice nice nohup script setsid stdbuf sudo timeout xargs "
    "bwrap capsh find flock systemd-run taskset unshare watch"
)
WRAPPERS = frozenset(shlex.split(_WRAP))
_SHORT = {
    "ionice": "cnPu",
    "nice": "n",
    "script": "c",
    "stdbuf": "eio",
    "sudo": "cCdDghpRrtTuU",
    "timeout": "ks",
    "xargs": "adEILLnPs",
}
_LONG = {
    "ionice": "--class --classdata --pgid --pid --uid",
    "nice": "--adjustment",
    "script": "--command",
    "stdbuf": "--error --input --output",
    "timeout": "--kill-after --signal",
    "sudo": "--chdir --close-from --command-timeout --group --host --prompt --role --type --user",
    "xargs": "--arg-file --delimiter --eof --max-args --max-chars --max-lines --max-procs --replace",
}


def skip_wrapper(name: str, words: Sequence[str], index: int) -> int:
    if name == "exec":
        return _skip_exec(words, index)
    mark = {"find": {"-exec", "-execdir"}, "bwrap": {"--"}, "capsh": {"--"}}.get(name)
    if mark is not None:
        while index < len(words) and words[index] not in mark:
            index += 1
        return index + 1 if index < len(words) else index
    if name == "timeout":
        index = _skip_flags(name, words, index)
        if index < len(words) and not words[index].startswith("-"):
            return index + 1
        return index
    index = _skip_flags(name, words, index)
    if name in {"taskset", "flock"} and index < len(words):
        return index + 1 if not words[index].startswith("-") else index
    return index


def script_command(tokens: Sequence[str]) -> str:
    index = 0
    while index < len(tokens):
        token = tokens[index]
        found = _script_at(tokens, index, token)
        if found is not None:
            return found
        if token == "--" or not token.startswith("-"):
            return ""
        index += 1 + int(_needs_value("script", token) and index + 1 < len(tokens))
    return ""


def _script_at(tokens: Sequence[str], index: int, token: str) -> str | None:
    if token in {"-c", "--command"}:
        return after_script(tokens, index + 1)
    if token.startswith("--command="):
        return token.split("=", 1)[1]
    if token.startswith("-") and not token.startswith("--") and "c" in token[1:]:
        attached = token[1:].split("c", 1)[1]
        return attached or after_script(tokens, index + 1)
    return None


def after_script(tokens: Sequence[str], index: int) -> str:
    if index < len(tokens) and tokens[index] == "--":
        index += 1
    return tokens[index] if index < len(tokens) else ""


def _skip_exec(words: Sequence[str], index: int) -> int:
    while index < len(words):
        token = words[index]
        if token == "--":
            return index + 1
        if token == "-a":
            return _skip_exec(words, index + 2 if index + 1 < len(words) else index + 1)
        if token.startswith("-a") and len(token) > 2:
            index += 1
            continue
        if token.startswith("-") and token != "-" and set(token[1:]) <= {"c", "l"}:
            index += 1
            continue
        return index
    return index


def _skip_flags(name: str, words: Sequence[str], index: int) -> int:
    while index < len(words) and words[index].startswith("-") and words[index] != "-":
        token = words[index]
        if token == "--":
            return index + 1
        index += 1 + int(_needs_value(name, token) and index + 1 < len(words))
    return index


def _needs_value(name: str, token: str) -> bool:
    if "=" in token:
        return False
    if token.startswith("--"):
        return token in _LONG.get(name, "").split()
    body = token[1:]
    shorts = _SHORT.get(name, "")
    for offset, character in enumerate(body, start=1):
        if character in shorts:
            return offset == len(body)
    return False
