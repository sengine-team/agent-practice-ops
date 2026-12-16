"""Decode recipes.json without treating a bad file as an empty queue."""

from __future__ import annotations

import json
import math
from typing import TypeGuard

from agent_ops.recipe_exec.records import (
    Record,
    as_status,
    check_division,
    check_timeout,
)
from agent_ops.recipe_runner.core import check_checkout


class _Object(dict[str, object]):
    """JSON object so a decoded row narrows to ``str`` keys and ``object`` values."""


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def decode_text(text: str) -> tuple[Record, ...]:
    """Decode a recipes.json document. Bad JSON or a bad row raises."""
    raw: object = json.loads(text, object_pairs_hook=_Object)
    return decode_records(raw)


def decode_records(raw: object) -> tuple[Record, ...]:
    if not _is_list(raw):
        raise ValueError("recipes.json must be an array")
    return tuple(_record(item) for item in raw)


def _record(row: object) -> Record:
    if not isinstance(row, _Object):
        raise ValueError("recipes.json rows must be objects")
    status = as_status(_text(row, "status"))
    record = Record(
        id=_segment(_text(row, "id")),
        repo=_text(row, "repo"),
        expected_sha=_text(row, "expected_sha"),
        argv=_strings(row, "argv"),
        division=check_division(_text(row, "division")),
        timeout_s=check_timeout(_num(row, "timeout_s")),
        status=status,
        created=_num(row, "created"),
        started=_optional_num(row, "started"),
        log_path=_text(row, "log_path"),
        brief_id=_text(row, "brief_id"),
        dispatch_id=_text(row, "dispatch_id"),
    )
    _validate(record)
    return record


def _validate(record: Record) -> None:
    recipe = record.recipe()
    _ = check_checkout(
        recipe,
        head_sha=recipe.expected_sha,
        porcelain="",
        log_path=record.log_path,
    )


def _text(row: _Object, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str):
        raise ValueError(f"recipes.json {key} must be a string")
    return value


def _num(row: _Object, key: str) -> float:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"recipes.json {key} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"recipes.json {key} must be finite")
    return number


def _optional_num(row: _Object, key: str) -> float | None:
    if row.get(key) is None:
        return None
    return _num(row, key)


def _strings(row: _Object, key: str) -> tuple[str, ...]:
    value = row.get(key)
    if not _is_list(value):
        raise ValueError(f"recipes.json {key} must be a list of strings")
    return tuple(_string(part, key) for part in value)


def _string(part: object, key: str) -> str:
    if not isinstance(part, str):
        raise ValueError(f"recipes.json {key} must be a list of strings")
    return part


def _segment(text: str) -> str:
    if not text or text in {".", ".."} or _separated(text):
        raise ValueError("recipes.json id must be a single path segment")
    return text


def _separated(text: str) -> bool:
    return "/" in text or "\\" in text or "\0" in text
