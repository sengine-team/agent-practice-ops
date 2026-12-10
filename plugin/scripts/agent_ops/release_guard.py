"""Shell parsing for the isolation guard: release commands and read-only tag queries."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.release_tags import is_tag_write

if TYPE_CHECKING:
    from collections.abc import Sequence

RELEASE_MSG = (
    "Automated agent sessions may not run sudo, pkexec, force-push, release, "
    "tag-writing or publish commands."
)
_RELEASE_RE = re.compile(
    r"(?:^|[;&|\n])\s*(?:"
    r"git\b[^\n;&|]*\bpush\b[^\n;&|]*(?:--force(?:-with-lease)?|-f\b|--tags\b)"
    r"|gh\s+release\b"
    r"|(?:npm|pnpm|yarn|cargo|uv)\s+publish\b"
    r"|twine\s+upload\b"
    r"|gem\s+push\b"
    r"|sudo\b"
    r"|pkexec\b"
    r"|rm\s+(?:-[^\n;&|]*r[^\n;&|]*f|-[^\n;&|]*f[^\n;&|]*r)\s+(?:/(?:\s|$|[;&|])|~(?:/|\s|$|[;&|]))"
    r")"
)
_RAW_TAG_RE = re.compile(r"(?:^|[;&|\n])\s*git\b[^\n;&|]*\btag\b")
RAW_PUSH_RE = re.compile(r"(?:^|[;&|\n])\s*git\b[^\n;&|]*\bpush\b")
_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "|&", ";;"})
_SHELL_META = ("$", "`", "(", ")", "<", ">")
_GIT_PATH_OPTS = ("--git-dir=", "--work-tree=", "--namespace=")
_GIT_VALUE_OPTS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
)


def split_segments(command: str) -> list[list[str]] | None:
    """Split a shell command into simple-command token lists, or None if unparseable."""
    text = command.replace("\\\n", " ").replace("\n", " ; ")
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in _SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(tok)
    return [seg for seg in segments if seg]


@dataclass(frozen=True)
class GitCall:
    """A parsed ``git`` invocation: ``-C`` dirs, other global options, subcommand, args."""

    chdirs: tuple[str, ...]
    other_globals: bool
    sub: str
    args: tuple[str, ...]
    shell_meta: bool = False


def _strip_stderr_merge(tokens: Sequence[str]) -> list[str]:
    out = list(tokens)
    while len(out) >= 3 and out[-3:] == ["2", ">&", "1"]:
        del out[-3:]
    return out


def _scan_globals(tokens: Sequence[str]) -> tuple[list[str], bool, int]:
    chdirs: list[str] = []
    other = False
    i = 1
    while i < len(tokens) and tokens[i].startswith("-"):
        opt = tokens[i]
        takes = opt in _GIT_VALUE_OPTS and i + 1 < len(tokens)
        if takes and opt == "-C":
            chdirs.append(tokens[i + 1])
        other = other or (takes and opt != "-C") or opt.startswith(_GIT_PATH_OPTS)
        i += 2 if takes else 1
    return chdirs, other, i


def parse_git(segment: Sequence[str]) -> GitCall | None:
    """Parse a segment that runs ``git``; None when the segment is not a git call."""
    tokens = _strip_stderr_merge(segment)
    if not tokens or tokens[0] != "git":
        return None
    meta = any(any(m in tok for m in _SHELL_META) for tok in tokens)
    chdirs, other, i = _scan_globals(tokens)
    sub = tokens[i] if i < len(tokens) else ""
    return GitCall(tuple(chdirs), other, sub, tuple(tokens[i + 1 :]), meta)


def is_release_step(git: GitCall) -> bool:
    """True when a git call pushes, or writes a tag."""
    return git.sub == "push" or (git.sub == "tag" and is_tag_write(git.args))


def blocks_release(command: str) -> bool:
    """True when ``command`` holds a release, publish, root, or tag-writing step."""
    if _RELEASE_RE.search(command):
        return True
    segments = split_segments(command)
    if segments is None:
        return bool(_RAW_TAG_RE.search(command))
    gits = (parse_git(seg) for seg in segments)
    return any(
        git is not None and git.sub == "tag" and is_tag_write(git.args) for git in gits
    )
