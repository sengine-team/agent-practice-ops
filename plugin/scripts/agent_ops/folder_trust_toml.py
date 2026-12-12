"""Comment-preserving TOML editing for Codex workspace folder trust."""

from __future__ import annotations

import json
import re
import tomllib

from agent_ops.jsontypes import JsonObject, loads_object

_TRUST_LINE_RE = re.compile(
    r'^(\s*trust_level\s*=\s*)(?:"(?:\\.|[^"\\])*"|\'[^\']*\'|[^#\s]+)(.*)$'
)


def _parse_toml(text: str) -> JsonObject | None:
    try:
        raw: dict[str, object] = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    return loads_object(json.dumps(raw, default=str))


def _parse_header(line: str) -> JsonObject | None:
    return _parse_toml(line.strip()) if line.lstrip().startswith("[") else None


def _codex_is_trusted(parsed: JsonObject, resolved: str) -> bool:
    projects = parsed.get("projects")
    entry = projects.get(resolved) if isinstance(projects, JsonObject) else None
    return isinstance(entry, JsonObject) and entry.get("trust_level") == "trusted"


def _update_project_section(lines: list[str], start: int, end: int) -> str:
    for idx in range(start + 1, end):
        body = lines[idx].rstrip("\r\n")
        if match := _TRUST_LINE_RE.match(body):
            ending = lines[idx][len(body) :] or "\n"
            lines[idx] = f'{match.group(1)}"trusted"{match.group(2)}{ending}'
            return "".join(lines)
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    if not lines[insert_at - 1].endswith("\n"):
        lines[insert_at - 1] += "\n"
    lines.insert(insert_at, 'trust_level = "trusted"\n')
    return "".join(lines)


def _edit_codex_toml(text: str, resolved: str) -> str:
    lines = text.splitlines(keepends=True)
    target = JsonObject(projects=JsonObject({resolved: JsonObject()}))
    start = next((i for i, ln in enumerate(lines) if _parse_header(ln) == target), None)
    if start is not None:
        end = next(
            (i for i in range(start + 1, len(lines)) if _parse_header(lines[i])),
            len(lines),
        )
        return _update_project_section(lines, start, end)
    section = f'[projects.{json.dumps(resolved, ensure_ascii=False)}]\ntrust_level = "trusted"\n'
    return f"{text.rstrip(chr(10))}\n\n{section}" if text.strip() else section


def update_codex_toml(raw: str, resolved: str) -> str | None:
    """Return updated Codex ``config.toml`` text trusting ``resolved``, or None."""
    parsed = _parse_toml(raw)
    if parsed is None or _codex_is_trusted(parsed, resolved):
        return None
    updated = _edit_codex_toml(raw, resolved)
    verified = _parse_toml(updated)
    return updated if verified and _codex_is_trusted(verified, resolved) else None
