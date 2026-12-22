from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import briefs, garden_escalation_evidence, garden_report

if TYPE_CHECKING:
    from agent_ops.brief_records import Severity


def _brief(
    brief_id: str, severity: Severity, created: float, resolved: float | None = None
) -> briefs.Brief:
    return briefs.Brief(
        id=brief_id,
        division="alpha",
        title=f"Title {brief_id}",
        summary="detail",
        severity=severity,
        created=created,
        resolved=resolved,
    )


def test_digest_sorts_open_briefs_by_severity_and_lists_closed_apart() -> None:
    open_briefs = [
        _brief("b-dec-new", "decision", 300.0),
        _brief("b-blk-old", "blocker", 100.0),
        _brief("b-dec-old", "decision", 200.0),
    ]
    closed = [_brief("b-done", "blocker", 50.0, resolved=400.0)]
    md = garden_report.render_markdown(
        "2026-12-18", "24h", [*open_briefs, *closed], [], {}
    )
    division, closed_part = md.split("## Closed in this window")
    order = [
        division.index(f"({bid})") for bid in ("b-blk-old", "b-dec-new", "b-dec-old")
    ]
    assert order == sorted(order)
    assert "b-done" not in division
    assert "(b-done)" in closed_part


def test_coverage_omits_subjects_with_no_recorded_turns() -> None:
    zero = (
        "[alpha] d-1: eligible=0, productive=0, no-op=0, thrash=0, excluded=0, "
        "no-op or thrash ratio=unknown"
    )
    busy = (
        "[alpha] d-2: eligible=3, productive=3, no-op=0, thrash=0, excluded=0, "
        "no-op or thrash ratio=0.0%"
    )
    md = garden_escalation_evidence.append_coverage(
        "# Digest", ["Window note", zero, busy]
    )
    assert "d-1" not in md
    assert "d-2" in md
    assert "1 subject(s) with no recorded turns omitted." in md
