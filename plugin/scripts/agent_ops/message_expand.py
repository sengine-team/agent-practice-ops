from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

_ANSI = {"\\": "\\", "'": "'", '"': '"', "n": "\n", "t": "\t", "r": "\r"}


def quoted_end(command: str, index: int) -> int:
    if command.startswith("$'", index):
        return _ansi_c(command, index + 2)[1]
    opener = command[index]
    if opener in {"'", '"'}:
        found = command.find(opener, index + 1)
        return len(command) if found < 0 else found + 1
    if opener == "`" or command.startswith(("$(", "${"), index):
        from agent_ops.message_env import subst_end

        return subst_end(command, index)
    return index + 2 if opener == "\\" and index + 1 < len(command) else index


def expand_line(line: str, environ: Mapping[str, str]) -> str:
    out: list[str] = []
    index = 0
    quote = ""
    while index < len(line):
        piece, index, quote = _expand_at(line, index, quote, environ)
        out.append(piece)
    return "".join(out)


def _expand_at(
    line: str, index: int, quote: str, env: Mapping[str, str]
) -> tuple[str, int, str]:
    from agent_ops.message_prefix import escape_at

    char = line[index]
    if quote == "'":
        return char, index + 1, "" if char == "'" else quote
    escaped = escape_at(line, index, quote)
    if escaped is not None:
        return escaped[0], escaped[1], quote
    found = _expanded_word(line, index, quote, env)
    if found is not None:
        return found[0], found[1], quote
    if char in {"'", '"'}:
        quote = "" if quote == char else quote or char
    return char, index + 1, quote


def _expanded_word(
    line: str, index: int, quote: str, env: Mapping[str, str]
) -> tuple[str, int] | None:
    from agent_ops.message_prefix import var_expand

    if line.startswith("$'", index):
        decoded, nxt = _ansi_c(line, index + 2)
        return shlex.quote(decoded), nxt
    found = var_expand(line, index, env)
    if found is not None:
        return found
    if line.startswith("$(", index) or line[index] == "`":
        return _subst(line, index, env)
    if not quote and line[index] == "{":
        return _brace(line, index)
    return None


def _ansi_c(text: str, index: int) -> tuple[str, int]:
    chars: list[str] = []
    while index < len(text):
        char = text[index]
        if char == "'":
            return "".join(chars), index + 1
        if char == "\\" and index + 1 < len(text):
            chars.append(_ANSI.get(text[index + 1], text[index + 1]))
            index += 2
            continue
        chars.append(char)
        index += 1
    return "".join(chars), index


def _subst(line: str, index: int, env: Mapping[str, str]) -> tuple[str, int]:
    start = index + 1 if line[index] == "`" else index + 2
    end = quoted_end(line, index)
    if end <= start:
        return line[index], index + 1
    inner = expand_line(line[start : end - 1], env).strip()
    found = _subst_text(inner)
    return (inner if found is None else found), end


def _subst_text(inner: str) -> str | None:
    from agent_ops.message_cli import script_stdout

    return script_stdout(inner)


def _brace(line: str, index: int) -> tuple[str, int] | None:
    end = line.find("}", index + 1)
    if end < 0:
        return None
    body = line[index + 1 : end]
    parts = body.split(",")
    if len(parts) < 2 or body.split() != [body]:
        return None
    return " ".join(parts), end + 1
