from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import message_env, message_prefix, message_split, message_wrap

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_SPLIT = frozenset({"&&", ";", "||", "|", "&", "(", ")"})
_LEAD_WORDS = "! { } case coproc do done elif else esac fi for function if in select then time until while"
_LEAD = frozenset(shlex.split(_LEAD_WORDS))
_SHELL_VALUE = frozenset({"-O", "+O", "-o", "+o", "--rcfile", "--init-file"})


def command_groups(line: str) -> list[list[str]]:
    try:
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.commenters = ""
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = line.split()
    groups: list[list[str]] = [[]]
    for token in tokens:
        if token in _SPLIT:
            groups.append([])
        else:
            groups[-1].append(token)
    return [group for group in groups if group]


def shell_script(tokens: Sequence[str]) -> str:
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("-") and not token.startswith("--") and "c" in token:
            return message_wrap.after_script(tokens, index + 1)
        if token == "--" or not token.startswith(("-", "+")):
            return stdin_script(tokens[index:])
        name = token.split("=", 1)[0]
        index += 2 if name in _SHELL_VALUE and "=" not in token else 1
    return ""


def stdin_script(tokens: Sequence[str]) -> str:
    if "<<<" not in tokens:
        return ""
    index = tokens.index("<<<") + 1
    return tokens[index] if index < len(tokens) else ""


def printed_script(tokens: Sequence[str]) -> str:
    words = ready_command(tokens)
    name = Path(words[0]).name if words else ""
    if name in {"cat", "tee"}:
        return stdin_script(words)
    if len(words) < 2 or name not in {"echo", "printf"}:
        return ""
    args = words[1:]
    if name == "echo":
        return " ".join(arg for arg in args if arg not in {"-n", "-e", "-E", "--"})
    fmt = args[0].replace("\\n", "\n")
    return args[1] if len(args) > 1 and fmt in {"%s", "%s\n"} else fmt


def assignment(token: str) -> tuple[str, str] | None:
    name, sep, value = token.partition("=")
    if sep and name.isidentifier():
        return name, value
    return None


def ready_command(
    tokens: Sequence[str], environ: Mapping[str, str] | None = None
) -> list[str]:
    words = message_prefix.strip_ticks(tokens)
    overlay = dict(os.environ if environ is None else environ)
    while True:
        prepared = message_prefix.strip_function(words)
        index = 0
        while index < len(prepared) and prepared[index] in _LEAD:
            index += 1
        nxt = _unwrap(message_prefix.strip_redirects(prepared[index:]), overlay)
        if nxt == words:
            return nxt
        words = nxt


def _unwrap(tokens: Sequence[str], overlay: dict[str, str]) -> list[str]:
    words = list(tokens)
    index = 0
    while index < len(words):
        head = words[index]
        name = Path(head).name
        assigned = assignment(head)
        if assigned is not None:
            overlay[assigned[0]] = assigned[1]
            index += 1
            continue
        if name == "busybox":
            index += 1
            continue
        if name == "env":
            return _after_env(words[index + 1 :], overlay)
        if name == "script" and message_wrap.script_command(words[index + 1 :]):
            break
        if name in message_wrap.WRAPPERS:
            index = message_wrap.skip_wrapper(name, words, index + 1)
            continue
        break
    return words[index:]


def _after_env(args: Sequence[str], overlay: Mapping[str, str]) -> list[str]:
    rest = list(args)
    budget = sum(len(word) for word in rest) + len(rest) + 8
    for _ in range(budget):
        end, split = message_env.skip_env(rest, 0)
        rest = rest[end:]
        if not split:
            return rest
        rest = [*message_split.split_words(split, overlay), *rest]
    return rest
