"""Host tool-permission policy parsed from ``[permissions]`` in config.toml."""

from __future__ import annotations

import io
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast

from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

PermissionLevel = Literal["prompt", "accept-edits", "auto", "bypass"]
PERMISSION_LEVELS: tuple[PermissionLevel, ...] = (
    "prompt",
    "accept-edits",
    "auto",
    "bypass",
)
_LEVEL_BY_VALUE: Mapping[object, PermissionLevel] = {
    level: level for level in PERMISSION_LEVELS
}
PERMISSION_ROLES: frozenset[str] = frozenset(
    {
        "oversee",
        "route",
        "plan",
        "consult",
        "research",
        "intake",
        "build",
        "review",
        "release",
    }
)
_VALID_ROLE_KEYS: frozenset[str] = PERMISSION_ROLES | frozenset(
    {"default", "high_irreversibility"}
)
_EMPTY_ROLES: Mapping[str, PermissionLevel] = MappingProxyType({})
_PERM_RANK: Mapping[PermissionLevel, int] = {
    "prompt": 0,
    "accept-edits": 1,
    "auto": 2,
    "bypass": 3,
}
HIGH_IRREVERSIBILITY = 3


@dataclass(frozen=True)
class PermissionPolicy:
    """Host tool-permission policy by role and unit irreversibility."""

    default: PermissionLevel = "bypass"
    roles: Mapping[str, PermissionLevel] = _EMPTY_ROLES
    high_irreversibility: PermissionLevel = "bypass"
    allow_commands: tuple[str, ...] = ()
    deny_commands: tuple[str, ...] = ()

    def for_role(self, role: str, irreversibility: int = 1) -> PermissionLevel:
        """Resolve effective permission level for ``role`` and ``irreversibility``."""
        chosen = self.roles.get(role, self.default)
        if irreversibility < HIGH_IRREVERSIBILITY:
            return chosen
        return min(chosen, self.high_irreversibility, key=_PERM_RANK.__getitem__)


def _command_list(key: str, raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        log_event("config-error", key=f"permissions.{key}", error="not a list")
        return ()
    items = cast("list[object]", raw)
    cleaned = tuple(
        s for item in items if isinstance(item, str) and (s := item.strip())
    )
    if len(cleaned) != len(items):
        log_event("config-error", key=f"permissions.{key}", error="bad command entry")
    return cleaned


def parse_permissions(table: Mapping[str, object]) -> PermissionPolicy:
    """Parse ``[permissions]`` from config.toml, logging bad entries."""
    parsed_lists: dict[str, tuple[str, ...]] = {}
    roles: dict[str, PermissionLevel] = {}
    for key, val in table.items():
        if key in ("allow_commands", "deny_commands"):
            parsed_lists[key] = _command_list(key, val)
            continue
        level = _LEVEL_BY_VALUE.get(val) if isinstance(val, str) else None
        if level is None:
            log_event(
                "config-error",
                key=f"permissions.{key}",
                error=f"bad permission level {val!r}",
            )
        elif key in _VALID_ROLE_KEYS:
            roles[key] = level
        else:
            log_event(
                "config-error",
                key=f"permissions.{key}",
                error=f"unknown permission role {key!r}",
            )
    return PermissionPolicy(
        default=roles.pop("default", "bypass"),
        roles=roles,
        high_irreversibility=roles.pop("high_irreversibility", "bypass"),
        allow_commands=parsed_lists.get("allow_commands", ()),
        deny_commands=parsed_lists.get("deny_commands", ()),
    )


_RAW_PREFIX = (
    r"(?:^|[;&|({\n])\s*(?:(?:if|then|elif|else|while|until|do|!|"
    r"command|exec|time|builtin|env)\s+)*(?:[A-Za-z_]\w*=\S*\s+)*"
)
SYSTEMD_RUN_COLLECT_REASON = (
    "Pass --collect (-G) to systemd-run --user so failed or timed-out "
    "transient units unload instead of lingering in systemctl --user --failed."
)
_SYSTEMD_RUN_SHORT_VALUE = frozenset({"H", "M", "C", "u", "p", "E"})
_SYSTEMD_RUN_SKIP_SHORT = frozenset({"H", "M", "C"})
_SYSTEMD_RUN_SKIP_LONG = frozenset(
    {"--help", "--version", "--scope", "--host", "--machine", "--capsule"}
)
_SYSTEMD_RUN_USER_LONG = {"--user": True, "--system": False}
_COLLECT_MODE = {
    "CollectMode=inactive-or-failed": True,
    "CollectMode=inactive": False,
}
_SYSTEMD_RUN_LONG_VALUE = frozenset(
    {
        "--host",
        "--machine",
        "--capsule",
        "--unit",
        "--property",
        "--description",
        "--slice",
        "--expand-environment",
        "--service-type",
        "--uid",
        "--gid",
        "--nice",
        "--working-directory",
        "--root-directory",
        "--setenv",
        "--output",
        "--json",
        "--job-mode",
        "--background",
        "--path-property",
        "--socket-property",
        "--on-active",
        "--on-boot",
        "--on-startup",
        "--on-unit-active",
        "--on-unit-inactive",
        "--on-calendar",
        "--timer-property",
    }
)
_SYSTEMD_RUN_RAW_RE = re.compile(
    rf"{_RAW_PREFIX}((?:/\S*/)?systemd-run)(?=\s|$|[;&|)}}])"
)
_RAW_STOP_FIRST = frozenset(";&|)}#\n")
_RAW_QUOTE_CHARS = frozenset("\"'\\")
_COLLECT_EFFECTIVE = frozenset({(True, False), (True, True), (None, True)})


@dataclass
class _SystemdRunOpts:
    is_user: bool = False
    skip: bool = False
    collect_flag: bool = False
    collect_prop: bool | None = None


def _parse_short_opt(body: str, rest: Iterator[str], opts: _SystemdRunOpts) -> None:
    for offset, char in enumerate(body):
        if char in _SYSTEMD_RUN_SHORT_VALUE:
            arg = body[offset + 1 :] or next(rest, "")
            opts.skip |= char in _SYSTEMD_RUN_SKIP_SHORT
            if char == "p":
                opts.collect_prop = _COLLECT_MODE.get(arg, opts.collect_prop)
            return
        opts.skip |= char == "h"
        opts.collect_flag |= char in ("G", "S")


def _parse_long_opt(token: str, rest: Iterator[str], opts: _SystemdRunOpts) -> None:
    name, sep, arg = token.partition("=")
    if not sep and name in _SYSTEMD_RUN_LONG_VALUE:
        arg = next(rest, "")
    opts.skip |= name in _SYSTEMD_RUN_SKIP_LONG
    opts.collect_flag |= name in ("--collect", "--shell")
    opts.is_user = _SYSTEMD_RUN_USER_LONG.get(name, opts.is_user)
    if name == "--property":
        opts.collect_prop = _COLLECT_MODE.get(arg, opts.collect_prop)


def _systemd_run_needs_collect(words: Sequence[str]) -> bool:
    if Path(next(iter(words), "")).name != "systemd-run":
        return False
    opts, rest = _SystemdRunOpts(), iter(words[1:])
    for token in rest:
        if token in ("--", "-") or not token.startswith("-"):
            break
        if token.startswith("--"):
            _parse_long_opt(token, rest, opts)
        else:
            _parse_short_opt(token[1:], rest, opts)
    collects = (opts.collect_prop, opts.collect_flag) in _COLLECT_EFFECTIVE
    return all((opts.is_user, not opts.skip, not collects))


def _raw_systemd_run_tokens(tail: str) -> list[str]:
    stream = io.StringIO(tail)
    lexer = shlex.shlex(stream, posix=True, punctuation_chars="();<>|&\n")
    lexer.commenters, lexer.whitespace, lexer.whitespace_split = "", " \t\r", True
    tokens: list[str] = []
    pos = 0
    try:
        while (tok := lexer.get_token()) is not None:
            end = stream.tell()
            if tok[:1] in _RAW_STOP_FIRST and not _RAW_QUOTE_CHARS.intersection(
                tail[pos:end]
            ):
                break
            tokens.append(tok)
            pos = end
    except ValueError:
        return tokens
    return tokens


def systemd_run_deny_reason(command: str, cmds: Sequence[Sequence[str]] | None) -> str:
    """Deny ``systemd-run --user`` services that omit ``--collect``."""
    if cmds is None:
        norm = command.replace("\\\n", " ")
        cmds = [
            _raw_systemd_run_tokens(norm[m.start(1) :])
            for m in _SYSTEMD_RUN_RAW_RE.finditer(norm)
        ]
    return SYSTEMD_RUN_COLLECT_REASON * any(map(_systemd_run_needs_collect, cmds))


def _pattern_tokens(pattern: str) -> list[str]:
    try:
        return shlex.split(pattern)
    except ValueError:
        return pattern.split()


def _words_match_prefix(words: Sequence[str], pattern: Sequence[str]) -> bool:
    if len(words) < len(pattern):
        return False
    head = words[0] if "/" in pattern[0] else Path(words[0]).name
    return [head, *words[1 : len(pattern)]] == list(pattern)


def _raw_matches(command: str, toks: Sequence[str]) -> bool:
    head = re.escape(toks[0]) if "/" in toks[0] else rf"(?:/\S*/)?{re.escape(toks[0])}"
    body = r"\s+".join([head, *map(re.escape, toks[1:])])
    return bool(re.search(rf"{_RAW_PREFIX}{body}(?:\s|$|[;&|)}}])", command))


def matched_deny_command(
    command: str,
    deny_commands: Sequence[str],
    cmds: Sequence[Sequence[str]] | None,
) -> str:
    """Return the first custom ``deny_commands`` prefix matched by ``command``, or empty."""
    for raw in deny_commands:
        toks = _pattern_tokens(raw)
        if not toks:
            continue
        hit = (
            _raw_matches(command, toks)
            if cmds is None
            else any(_words_match_prefix(words, toks) for words in cmds)
        )
        if hit:
            return raw
    return ""
