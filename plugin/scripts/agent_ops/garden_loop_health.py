"""Read-only P7 loop-health detectors: 7d path churn and TTFF p50/p90."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.garden_loop_health_churn import (
    DEFAULT_MIN_PATH_HITS as DEFAULT_MIN_PATH_HITS,
)
from agent_ops.garden_loop_health_churn import PathChurnFinding as PathChurnFinding
from agent_ops.garden_loop_health_churn import detect_path_churn as detect_path_churn
from agent_ops.garden_loop_health_evidence import TURN_PREFIX as TURN_PREFIX
from agent_ops.garden_loop_health_evidence import TurnEvidence as TurnEvidence
from agent_ops.garden_loop_health_evidence import reset_reviews as reset_reviews
from agent_ops.garden_loop_health_evidence import (
    scan_turn_evidence as scan_turn_evidence,
)
from agent_ops.garden_loop_health_io import DEFAULT_WINDOW_DAYS as DEFAULT_WINDOW_DAYS
from agent_ops.garden_loop_health_io import add_run_subjects as add_run_subjects
from agent_ops.garden_loop_health_io import worker_inventory as worker_inventory
from agent_ops.garden_loop_health_native_turns import native_turns as native_turns
from agent_ops.garden_loop_health_recurrence import scan_recurrence as scan_recurrence
from agent_ops.garden_loop_health_ttff import TtffSummary as TtffSummary
from agent_ops.garden_loop_health_ttff import compute_ttff as compute_ttff
from agent_ops.garden_loop_health_turns import Turn as Turn
from agent_ops.garden_loop_health_turns import scan_turns as scan_turns

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _fmt_sec(sec: float) -> str:
    if sec < 60.0:
        return f"{sec:.0f}s"
    return f"{sec / 60.0:.1f}m" if sec < 3600.0 else f"{sec / 3600.0:.1f}h"


@dataclass(frozen=True)
class LoopHealthReport:
    """Combined 7d path-churn and TTFF summary for Garden digests."""

    window_days: int
    path_churn: tuple[PathChurnFinding, ...]
    ttff: TtffSummary

    def finding_lines(self) -> tuple[str, ...]:
        """Return concise single-line Garden findings."""
        d = self.window_days
        lines = [
            f"loop-health: repeated churn in {f.repo}:{f.path} "
            f"(reversals={f.reversals}, conflicts={f.conflicts}, {d}d)"
            for f in self.path_churn
        ]
        p50, p90 = self.ttff.p50_seconds, self.ttff.p90_seconds
        if p50 is not None and p90 is not None:
            lines.append(
                f"loop-health: TTFF p50={_fmt_sec(p50)} p90={_fmt_sec(p90)} "
                f"(n={self.ttff.sample_count}, {d}d)"
            )
        return tuple(lines)

    def markdown_section(self) -> str:
        """Render a Markdown section for Garden digests, or empty when quiet."""
        lines = self.finding_lines()
        if not lines:
            return ""
        body = "\n".join(f"- {ln}" for ln in lines)
        return f"## Loop Health ({self.window_days}d)\n\n{body}\n"


def scan_loop_health(
    repos: Sequence[Path],
    *,
    state_dir: Path | None = None,
    now: float | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    min_path_hits: int = DEFAULT_MIN_PATH_HITS,
) -> LoopHealthReport:
    """Run all read-only P7 loop-health detectors over ``window_days``."""
    t = time.time() if now is None else now
    churn = detect_path_churn(
        repos,
        state_dir=state_dir,
        now=t,
        window_days=window_days,
        min_hits=min_path_hits,
    )
    ttff = compute_ttff(state_dir=state_dir, now=t, window_days=window_days)
    return LoopHealthReport(window_days, churn, ttff)
