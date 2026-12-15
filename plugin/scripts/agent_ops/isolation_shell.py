"""Recognize shell mutations in read-only agent sessions."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

_SHELL_QUOTED_RE = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.", re.DOTALL)
_PYTHON_HEREDOC = re.compile(
    r"(?P<prefix>(?:[\w./= \t>\-]+(?:&&|\|\||[;|\n]))*)"
    r"[ \t]*(?:env[ \t]+)?(?:[A-Za-z_]\w*=[\w./-]*[ \t]+)*"
    r"(?:uv[ \t]+run[ \t]+)?(?:[\w./-]+/)?python(?:[23](?:\.\d+)?)?"
    r"(?:[ \t]+-[bBdEiIOPqRsSuvx]+)*(?:[ \t]+-)?[ \t]*"
    r"<<(?P<tabs>-?)[ \t]*(?P<quote>['\"]?)(?P<tag>\w+)(?P=quote)[ \t]*\n"
)
_MUTATING_SHELL_RE = re.compile(
    r"(?:^|[;&|\n])\s*(?:git\s+(?:commit|push|add|checkout|switch|reset|clean)\b"
    r"|rm\s+|mv\s+|cp\s+|sed\s+-i\b|tee\s+)"
    r"|(?<![0-9&])>>?\s*(?!/dev/null\b)"
)


def is_chat(environ: Mapping[str, str]) -> bool:
    """Whether the session is an attended owner chat session."""
    return bool(
        environ.get("AGENT_OPS_CHAT_SUBJECT", "").strip()
        and not environ.get("AGENT_RUNS_UNIT")
    )


def readonly_actor(environ: Mapping[str, str], mode: str) -> str:
    """Role label for read-only PreToolUse denials."""
    if is_chat(environ):
        return f"Read-only owner chat session (`{mode}`)"
    return f"Dispatched `{mode}` worker is read-only and"


def is_mutating_shell(command: str) -> bool:
    if header := _PYTHON_HEREDOC.match(command):
        body = command[header.end() :]
        indent = r"\t*" if header["tabs"] else ""
        end = re.search(rf"^{indent}{header['tag']}$", body, re.MULTILINE)
        if end and (header["quote"] or not re.search(r"[$`\\]", body[: end.start()])):
            command = header["prefix"] + body[end.end() :]
    return bool(_MUTATING_SHELL_RE.search(_SHELL_QUOTED_RE.sub('""', command)))
