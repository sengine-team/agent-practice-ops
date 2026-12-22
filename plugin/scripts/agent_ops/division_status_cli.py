"""CLI handlers and garden-digest parsing for all-division status reports."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, garden_report
from agent_ops.division_status_cache import fingerprint
from agent_ops.division_status_render import format_age, report_to_dict
from agent_ops.division_status_store import (
    classify,
    handoff_rows,
    row_division,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from agent_ops.division_status import StatusOptions, StatusReportResult
    from agent_ops.division_status_cache import DisplayCache, Label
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
    findings.sort(key=lambda line: not line.startswith("Proposed backlog — "))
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


def _brief_labels(path: Path, evidence: briefs.WorkEvidence) -> list[Label]:
    labels: list[Label] = []
    for row, state in classify(divisions.read_json_list(path), evidence):
        div = str(row.get("division") or "")
        if not div or state not in ("open", "linked", "review"):
            continue
        sev = str(row.get("severity") or "decision")
        title = str(row.get("title") or row.get("id") or "brief")
        label = f"[{sev}] {title}"
        if row.get("id"):
            label += f" ({row['id']})"
        if state == "linked":
            label += f" → {row['handoff_id']}"
        if state == "open" and row.get("resolved") is not None:
            label += " [completion conflict]"
        labels.append((state, div, label))
    return labels


def collect_briefs(
    root: Path, evidence: briefs.WorkEvidence, cache: DisplayCache
) -> dict[str, dict[str, list[str]]]:
    by_state: dict[str, dict[str, list[str]]] = {"open": {}, "linked": {}, "review": {}}
    context = fingerprint([1, sorted(evidence.protected), sorted(evidence.handoffs)])
    for path in (*sorted((root / "briefs").glob("*.json")), root / "briefs.json"):
        labels = cache.labels(
            str(path), [path], context, lambda path=path: _brief_labels(path, evidence)
        )
        for state, div, label in labels:
            if state in by_state:
                by_state[state].setdefault(div, []).append(label)
    return by_state


def _handoff_labels(root: Path, loaded: dict[str, divisions.Division]) -> list[Label]:
    labels: list[Label] = []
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
        labels.append(("handoff", div, f"{hid} [{state}] {title}"))
    return labels


def collect_handoffs(root: Path, cache: DisplayCache) -> dict[str, list[str]]:
    loaded = divisions.load_divisions()
    context = fingerprint([2, repr(loaded)])
    paths = [root / "handoffs.json"]
    for directory in (root / "handoffs", root / "handoffs/inbox"):
        paths.extend((directory, *sorted(directory.glob("*.json"))))
    labels = cache.labels(
        "handoffs", paths, context, lambda: _handoff_labels(root, loaded)
    )
    by_div: dict[str, list[str]] = {}
    for _, name, title in labels:
        by_div.setdefault(name, []).append(title)
    return by_div
