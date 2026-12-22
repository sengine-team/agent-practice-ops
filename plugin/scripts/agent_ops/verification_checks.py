"""Validate the check kinds and command arguments in an acceptance contract."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal, TypeIs

type CheckKind = Literal["path", "pytest", "cli", "live", "manual"]

_LIVE_COMMANDS = {
    ("--help",),
    ("brief", "--help"),
    ("brief", "list"),
    ("brief", "list", "--help"),
    ("consolidate", "--help"),
}


@dataclass(frozen=True)
class Check:
    kind: CheckKind
    path: str = ""
    node: str = ""
    argv: tuple[str, ...] = ()
    expect: str = ""
    exit: int = 0
    reviewer: str = ""


def required_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be a nonempty string without NUL")
    return value


def is_array(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _relative(raw: object, field: str) -> str:
    value = required_text(raw, field)
    relative, _, selector = (
        value.partition("::") if field == "node" else (value, "", "")
    )
    if field == "node" and (not selector.strip() or relative.startswith("-")):
        raise ValueError("node must name a pytest test")
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"{field} must name a checkout-relative path")
    return value


def parse_check(data: dict[str, object]) -> Check:
    kind = data.pop("kind", None)
    match kind:
        case "path":
            result = Check("path", path=_relative(data.pop("path", None), "path"))
        case "pytest":
            result = Check("pytest", node=_relative(data.pop("node", None), "node"))
        case "cli":
            result = _command_check("cli", data)
        case "live":
            result = _command_check("live", data)
        case "manual":
            result = Check(
                "manual", reviewer=required_text(data.pop("reviewer", None), "reviewer")
            )
        case _:
            raise ValueError(f"unknown check kind: {kind!r}")
    if data:
        raise ValueError(
            f"unexpected {result.kind} check fields: {', '.join(sorted(data))}"
        )
    return result


def _command_check(kind: Literal["cli", "live"], data: dict[str, object]) -> Check:
    words = data.pop("argv", None)
    if not is_array(words) or not words:
        raise ValueError("argv must be a nonempty array of strings")
    argv = tuple(required_text(word, "argv element") for word in words)
    entry_point = "plugin/scripts/agent-ops" if kind == "cli" else "agent-ops"
    if argv[0] != entry_point:
        raise ValueError(f"{kind} argv must use {entry_point}")
    if kind == "live":
        tail = argv[1:]
        preview = (
            len(tail) == 3
            and tail[:2] == ("consolidate", "--division")
            and not tail[2].startswith("-")
        )
        if tail not in _LIVE_COMMANDS and not preview:
            raise ValueError("live argv must use an allowed read-only command")
    code = data.pop("exit", 0) if kind == "cli" else 0
    if type(code) is not int:
        raise ValueError("exit must be an integer")
    return Check(
        kind,
        argv=argv,
        expect=required_text(data.pop("expect", None), "expect"),
        exit=code,
    )
