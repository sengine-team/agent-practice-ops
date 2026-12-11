"""Recognize shell mutations in read-only agent sessions."""

from __future__ import annotations

import re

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


def is_mutating_shell(command: str) -> bool:
    if header := _PYTHON_HEREDOC.match(command):
        body = command[header.end() :]
        indent = r"\t*" if header["tabs"] else ""
        end = re.search(rf"^{indent}{header['tag']}$", body, re.MULTILINE)
        if end and (header["quote"] or not re.search(r"[$`\\]", body[: end.start()])):
            command = header["prefix"] + body[end.end() :]
    return bool(_MUTATING_SHELL_RE.search(_SHELL_QUOTED_RE.sub('""', command)))
