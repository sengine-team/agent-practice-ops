"""Shell command extraction and host inference for determinism transcript parsing."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from agent_ops.garden_determinism_types import JsonObj, decode_object, is_obj

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_SHELL_TOOL_NAMES = frozenset(
    {
        "bash",
        "exec",
        "exec_command",
        "run_command",
        "run_shell",
        "run_terminal_command",
        "shell",
        "shell_command",
        "terminal",
    }
)
_CMD_ATTR_RE = re.compile(
    r"""\b(?:cmd|command)\s*[:=]\s*(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|`((?:\\.|[^`\\])*)`)"""
)


def _unquote(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            decoded: object = json.loads(text)
            return decoded.strip() if isinstance(decoded, str) else text[1:-1].strip()
        except ValueError:
            return text[1:-1].strip()
    return text


def _shell_cmd_from_mapping(args: JsonObj) -> str:
    for key in ("CommandLine", "command", "cmd", "script"):
        if cmd := _unquote(args.get(key)):
            return cmd
    return ""


def _unescape_quoted(raw: str) -> str:
    try:
        decoded: object = json.loads(f'"{raw}"')
        return decoded.strip() if isinstance(decoded, str) else raw.strip()
    except ValueError:
        return _unescape_js(raw)


_JS_ESC_RE = re.compile(r"""\\([nrt\\'"`])""")
_JS_ESC_MAP = {"n": "\n", "r": "\r", "t": "\t"}


def _unescape_js(raw: str) -> str:
    return _JS_ESC_RE.sub(
        lambda m: _JS_ESC_MAP.get(m.group(1), m.group(1)), raw
    ).strip()


def _extract_attr_cmds(raw: str) -> tuple[str, ...]:
    found: list[str] = []
    for match in _CMD_ATTR_RE.finditer(raw):
        if match.group(1) is not None:
            cmd = _unescape_quoted(match.group(1))
        else:
            lit = match.group(2) if match.group(2) is not None else match.group(3)
            cmd = _unescape_js(lit)
        if cmd:
            found.append(cmd)
    return tuple(found)


def shell_cmds(name: str, raw: object) -> tuple[str, ...]:
    """Extract shell command string(s) when ``name`` is a shell/exec tool."""
    if name.strip().lower() not in _SHELL_TOOL_NAMES:
        return ()
    if is_obj(raw):
        cmd = _shell_cmd_from_mapping(raw)
        return (cmd,) if cmd else ()
    if not isinstance(raw, str):
        return ()
    if parsed := decode_object(raw):
        cmd = _shell_cmd_from_mapping(parsed)
        return (cmd,) if cmd else ()
    if found := _extract_attr_cmds(raw):
        return found
    return (raw.strip(),) if raw.strip() else ()


def _host_from_obj(obj: JsonObj) -> str:
    kind = obj.get("type")
    if kind in ("USER_INPUT", "PLANNER_RESPONSE"):
        return "agy"
    if kind in ("session_meta", "response_item", "turn_context", "event_msg"):
        return "codex"
    if kind in ("user", "assistant") and is_obj(obj.get("message")):
        return "claude"
    if is_obj(obj.get("params")) and obj.get("method"):
        return "grok"
    if obj.get("role") in ("user", "assistant") and is_obj(obj.get("message")):
        return "grok"
    return ""


def infer_host(path: Path | None, objects: Sequence[JsonObj]) -> str:
    """Infer host name from parsed transcript objects or file path."""
    for obj in objects:
        if detected := _host_from_obj(obj):
            return detected
    raw = str(path).lower() if path is not None else ""
    markers = (
        ("claude", "/.claude/"),
        ("codex", "/.codex/"),
        ("grok", "/.grok/"),
        ("agy", "antigravity-cli"),
    )
    return next((host for host, token in markers if token in raw), "")
