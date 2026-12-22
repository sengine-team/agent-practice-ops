"""Add opt-in usage report sections to the existing text and JSON output."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeIs

if TYPE_CHECKING:
    from argparse import ArgumentParser, Namespace
    from collections.abc import Mapping

_FLAGS = {
    "by_role": "Show usage by session role",
    "by_model": "Show measured usage by host and model, and by role and model",
    "by_plugin": "Count explicit plugin or skill invocations",
    "by_tool": "Count tool call attempts",
    "context_size": "Show observed per-turn input peaks and large-context sessions",
}
_TITLES = {
    "by_role": "Usage by role",
    "by_model": "Usage by host and model",
    "by_role_model": "Usage by role, host and model",
    "by_plugin": "Plugin and skill invocations",
    "by_tool": "Tool call attempts",
}


def add_breakdown_flags(parser: ArgumentParser) -> None:
    """Register only the optional breakdown switches on the usage subparser."""
    for name, help_text in _FLAGS.items():
        parser.add_argument(
            "--" + name.replace("_", "-"), action="store_true", help=help_text
        )


@dataclass(frozen=True)
class BreakdownSelection:
    by_role: bool = False
    by_model: bool = False
    by_plugin: bool = False
    by_tool: bool = False
    context_size: bool = False

    @classmethod
    def from_args(cls, args: Namespace) -> BreakdownSelection:
        return cls(**{name: getattr(args, name, False) is True for name in _FLAGS})

    def section_names(self) -> tuple[str, ...]:
        keys = [name for name in _FLAGS if getattr(self, name) is True]
        if self.by_model:
            keys.insert(keys.index("by_model") + 1, "by_role_model")
        if self.by_tool or self.by_plugin:
            keys.append("activity_coverage")
        return tuple(keys)


def breakdown_section(
    selection: BreakdownSelection, sections: Mapping[str, object]
) -> dict[str, object]:
    """Return the optional JSON fields for merging into the existing report."""
    keys = selection.section_names()
    if not keys:
        return {}
    return {"breakdowns": {"version": 1, **{key: sections[key] for key in keys}}}


def _is_dict(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


def _object(value: object) -> TypeIs[dict[str, object]]:
    return _is_dict(value) and all(isinstance(key, str) for key in value)


def _rows(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _number(value: object) -> str:
    return f"{value:,}" if isinstance(value, int) else "unavailable"


def _row_lines(rows: object) -> list[str]:
    if not _rows(rows) or not rows:
        return ["  (no observations)"]
    lines: list[str] = []
    for row in rows:
        if _object(row):
            fields = [
                f"{key.replace('_', ' ')}={_number(value) if isinstance(value, int) else value}"
                for key, value in row.items()
            ]
            lines.append("  " + ", ".join(fields))
    return lines


def _coverage_lines(value: object) -> list[str]:
    if not _object(value):
        return []
    return _row_lines(
        [{"host": host, **counts} for host, counts in value.items() if _object(counts)]
    )


def _distribution(value: dict[str, object]) -> str:
    return ", ".join(
        f"{key}={_number(value.get(key))}" for key in ("p50", "p90", "max")
    )


def _context_lines(context: object) -> list[str]:
    if not _object(context):
        return ["Context size unavailable"]
    lines = [
        "Context size (observed peak input tokens per logical turn)",
        f"  {_distribution(context)}",
    ]
    overhead = context.get("prompt_overhead")
    if _object(overhead):
        lines.append(f"  Prompt overhead tokens: {_distribution(overhead)}")
    lines.extend(
        (
            "  Largest sessions (at least 100,000 input tokens)",
            *_row_lines(context.get("top_sessions")),
            "  Context coverage by host",
            *_coverage_lines(context.get("coverage")),
        )
    )
    return lines


def render_breakdowns(
    selection: BreakdownSelection, sections: Mapping[str, object]
) -> list[str]:
    """Return lines for the selected text sections, in the same order as JSON."""
    lines: list[str] = []
    for key in selection.section_names():
        data = sections[key]
        if key == "context_size":
            lines.extend(_context_lines(data))
        elif key == "activity_coverage":
            lines.extend(("Activity coverage by host", *_coverage_lines(data)))
        else:
            lines.extend((_TITLES[key], *_row_lines(data)))
    return lines
