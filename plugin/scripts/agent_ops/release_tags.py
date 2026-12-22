"""Reading ``git tag`` arguments: tag writes versus read-only queries, and create calls."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

_TAG_LIST_FLAGS = frozenset(
    {
        "-l",
        "--list",
        "--contains",
        "--no-contains",
        "--points-at",
        "--merged",
        "--no-merged",
        "-v",
        "--verify",
    }
)
_TAG_VALUE_FLAGS = frozenset(
    {
        "--sort",
        "--format",
        "--contains",
        "--no-contains",
        "--points-at",
        "--merged",
        "--no-merged",
    }
)
_TAG_WRITE_LONG = frozenset(
    {
        "--annotate",
        "--sign",
        "--local-user",
        "--force",
        "--delete",
        "--message",
        "--file",
        "--edit",
        "--cleanup",
        "--trailer",
        "--create-reflog",
    }
)
_TAG_WRITE_SHORT = frozenset("asufdmFe")


def _long_tag_kind(arg: str) -> str:
    name = arg.split("=", 1)[0]
    if name in _TAG_WRITE_LONG:
        return "write"
    kind = "list" if name in _TAG_LIST_FLAGS else "flag"
    return f"{kind}+value" if name in _TAG_VALUE_FLAGS and "=" not in arg else kind


def _tag_arg_kind(arg: str) -> str:
    if not arg.startswith("-") or arg == "-":
        return "positional"
    if arg.startswith("--"):
        return _long_tag_kind(arg)
    if arg.startswith("-n"):
        return "list"
    if any(ch in _TAG_WRITE_SHORT for ch in arg[1:]):
        return "write"
    return "list" if arg in _TAG_LIST_FLAGS else "flag"


def is_tag_write(args: Sequence[str]) -> bool:
    """True when ``git tag <args>`` creates, moves, or deletes a tag."""
    kinds: list[str] = []
    skip = False
    for arg in args:
        kind = "value" if skip else _tag_arg_kind(arg)
        if kind == "write":
            return True
        skip = kind.endswith("+value")
        kinds.append(kind)
    listing = any(k.startswith("list") for k in kinds)
    return "positional" in kinds and not listing


def _tag_option(arg: str) -> int | None:
    """Tokens an allowed ``git tag`` option consumes after it, or None if not allowed."""
    if arg in ("-a", "--annotate") or arg.startswith("--message="):
        return 0
    if arg == "--message":
        return 1
    if arg.startswith("--"):
        return None
    flags, m_flag, rest = arg[1:].partition("m")
    if set(flags) - {"a"}:
        return None
    return 1 if m_flag and not rest else 0


def tag_positionals(args: Sequence[str]) -> list[str] | None:
    """Names and commits in a ``git tag`` create call, or None for a disallowed option."""
    positionals: list[str] = []
    skip = 0
    for idx, arg in enumerate(args):
        if skip:
            skip -= 1
            continue
        if not arg.startswith("-"):
            positionals.append(arg)
            continue
        take = _tag_option(arg)
        if take is None or idx + take >= len(args):
            return None
        skip = take
    return positionals


_RM_OPT_RE = re.compile(r"^-.+")
_RM_REC_RE = re.compile(r"^(?:--recursive|-[^-]*[rR])")
_RM_FORCE_RE = re.compile(r"^(?:--force|-[^-]*f)")
_ROOT_PATH_RE = re.compile(r"^(?:~(?:/|$)|/+\.?$)")


def is_dangerous_rm(args: Sequence[str]) -> bool:
    """True when ``rm <args>`` passes recursive + force flags against ``/`` or ``~``."""
    cut = args.index("--") if "--" in args else len(args)
    opts = [a for a in args[:cut] if _RM_OPT_RE.match(a)]
    paths = [a for a in args[:cut] if not _RM_OPT_RE.match(a)] + list(args[cut + 1 :])
    return (
        any(_RM_REC_RE.match(o) for o in opts)
        and any(_RM_FORCE_RE.match(o) for o in opts)
        and any(_ROOT_PATH_RE.match(p) for p in paths)
    )
