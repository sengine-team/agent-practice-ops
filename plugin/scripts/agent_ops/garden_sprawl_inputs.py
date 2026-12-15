"""Decode the Sprawl config, baseline and check report used by Garden."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from pathlib import Path

BASELINE_PATH = ".agent-practice-sprawl/baseline.json"
_DEFAULT_CAP = 20


def _is_table(raw: object) -> TypeGuard[dict[str, object]]:
    return isinstance(raw, dict)


def _is_list(raw: object) -> TypeGuard[list[object]]:
    return isinstance(raw, list)


def table(raw: object, label: str) -> dict[str, object]:
    if not _is_table(raw):
        raise ValueError(f"{label} must be an object")
    return raw


def accepted_cap(config: dict[str, object]) -> int:
    guardrails = table(config.get("guardrails", {}), "guardrails")
    cap = guardrails.get("max_accepted", _DEFAULT_CAP)
    if type(cap) is not int or cap < 0:
        raise ValueError("guardrails.max_accepted must be a non-negative integer")
    return cap


def baseline_sections(repo: Path) -> dict[str, object]:
    try:
        contents = (repo / BASELINE_PATH).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    raw = table(json.loads(contents), BASELINE_PATH)
    return table(raw.get("sections"), f"{BASELINE_PATH} sections")


def _module_names(config: dict[str, object]) -> set[str]:
    rows = config.get("module", [])
    if not _is_list(rows):
        raise ValueError("module must be an array of tables")
    return {
        name
        for row in rows
        if isinstance(name := table(row, "module").get("name"), str)
    }


def check_findings(check_json: str) -> list[dict[str, object]]:
    """Validate the findings array from a Sprawl JSON report."""
    report = table(json.loads(check_json), "Sprawl check report")
    rows = report.get("findings")
    if not _is_list(rows):
        raise ValueError("Sprawl check report must contain a findings array")
    return [table(row, "Sprawl finding") for row in rows]


def redesigns(config: dict[str, object], check_json: str) -> dict[str, str]:
    """Read one unresolved redesign detail per configured module."""
    modules = _module_names(config)
    due: dict[str, str] = {}
    for row in check_findings(check_json):
        module, detail = row.get("identity"), row.get("detail")
        if (
            row.get("kind") == "redesign-due"
            and row.get("severity") == "fail"
            and isinstance(module, str)
            and module in modules
            and isinstance(detail, str)
        ):
            due[module] = min(detail, due.get(module, detail))
    return due
