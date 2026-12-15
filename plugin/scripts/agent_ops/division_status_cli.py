"""CLI handlers and garden-digest parsing for all-division status reports."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, garden_report
from agent_ops.division_status_render import format_age, report_to_dict
from agent_ops.division_status_store import (
    handoff_rows,
    is_open_brief,
    row_division,
    store_rows,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from agent_ops.division_status import StatusOptions, StatusReportResult
    from agent_ops.division_status_render import AllDivisionsReport

GARDEN_STALE_SECONDS = 24 * 3600.0


def parse_garden_file(path: Path, moment: float) -> tuple[str, list[str], bool]:
    """Read one garden Markdown digest and classify freshness and findings."""
    if not path.is_file():
        return "missing", [], True
    try:
        age = max(0.0, moment - path.stat().st_mtime)
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "unreadable", [], True
    findings = [line[2:].strip() for line in text.splitlines() if line.startswith("- ")]
    stale = age > GARDEN_STALE_SECONDS
    prefix = "stale" if stale else "fresh"
    detail = f"{len(findings)} finding(s)" if findings else "clean"
    return f"{prefix} ({format_age(age)} ago, {detail})", findings, stale


def add_report_flags(cmd: argparse.ArgumentParser) -> None:
    """Attach ``--report``, ``--refresh``, ``--max-age``, and ``--output`` to ``divisions``."""
    _ = cmd.add_argument(
        "--report",
        action="store_true",
        help="ensure and print the deterministic all-division status report",
    )
    _ = cmd.add_argument(
        "--refresh",
        action="store_true",
        help="with --report: regenerate even if the cached report is fresh",
    )
    _ = cmd.add_argument(
        "--max-age",
        dest="max_age",
        default="1h",
        help="with --report: reuse cached report when newer than this (default: 1h)",
    )
    _ = cmd.add_argument(
        "--output",
        default="",
        help="with --report: custom Markdown report output path",
    )


def run_divisions_report_cli(
    args: argparse.Namespace,
    make_opts: Callable[[float, bool, Path | None], StatusOptions],
    ensure_fn: Callable[[StatusOptions], StatusReportResult],
    build_fn: Callable[[], AllDivisionsReport],
) -> int:
    """Execute ``agent-ops divisions --report`` from parsed CLI arguments."""
    refresh = bool(getattr(args, "refresh", False))
    max_age = str(getattr(args, "max_age", "1h") or "1h")
    output = str(getattr(args, "output", "") or "")
    json_out = bool(getattr(args, "json_out", False))
    try:
        max_age_s = max(0.0, 1000.0 - garden_report.cutoff_time(max_age, 1000.0))
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    out_path = Path(output).expanduser() if output.strip() else None
    res = ensure_fn(make_opts(max_age_s, refresh or json_out, out_path))
    if json_out:
        report = res.report or build_fn()
        payload = {
            "path": str(res.path),
            "reason": res.reason,
            **report_to_dict(report),
        }
        _ = sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return 0
    _ = sys.stdout.write(f"status-report ({res.reason}): {res.path}\n\n{res.markdown}")
    return 0


def collect_briefs(root: Path) -> dict[str, list[str]]:
    """Collect open briefs grouped by division."""
    by_div: dict[str, list[str]] = {}
    for row in store_rows(root, "briefs", root / "briefs.json"):
        div = str(row.get("division") or "")
        if is_open_brief(row) and div:
            sev = str(row.get("severity") or "decision")
            title = str(row.get("title") or row.get("id") or "brief")
            by_div.setdefault(div, []).append(f"[{sev}] {title}")
    return by_div


def collect_handoffs(root: Path) -> dict[str, list[str]]:
    """Collect pending queue handoffs and unread inbox notices grouped by division."""
    by_div: dict[str, list[str]] = {}
    loaded = divisions.load_divisions()
    rows = sorted(handoff_rows(root), key=lambda item: not item[0].get("after_handoff"))
    for row, is_inbox in rows:
        div = row_division(row, loaded)
        if not div:
            continue
        hid = str(row.get("id") or "")
        title = str(row.get("title") or hid or "handoff")
        dep = row.get("after_handoff")
        state = (
            "inbox"
            if is_inbox
            else "delivered"
            if row.get("delivered") is not None
            else "queued"
        )
        if state == "queued" and isinstance(dep, str) and dep:
            state = f"wake on closure of {dep} or after 30m"
        by_div.setdefault(div, []).append(f"{hid} [{state}] {title}")
    return by_div
