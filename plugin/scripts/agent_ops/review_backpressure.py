"""Per-division ``max_pending_review`` backpressure config and verdicts."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.review_backpressure_io import is_dict, read_pending_counts

if TYPE_CHECKING:
    from collections.abc import Mapping

DEFAULT_MAX_PENDING_REVIEW = 5


def _non_neg_int(raw: object) -> int | None:
    return raw if type(raw) is int and raw >= 0 else None


@dataclass(frozen=True)
class BackpressureConfig:
    """Global and per-division ``max_pending_review`` limits (0 disables)."""

    default_limit: int = DEFAULT_MAX_PENDING_REVIEW
    division_limits: Mapping[str, int] = field(default_factory=dict[str, int])

    def limit_for(self, division: str) -> int:
        """Return the effective limit for ``division`` (0 disables)."""
        return self.division_limits.get(division, self.default_limit)


@dataclass(frozen=True)
class PendingReviewCounts:
    """Breakdown of pending review load for one division."""

    done_unmerged: int = 0
    in_flight: int = 0
    open_review_briefs: int = 0

    @property
    def total(self) -> int:
        return self.done_unmerged + self.in_flight + self.open_review_briefs


@dataclass(frozen=True)
class BackpressureVerdict:
    """Admission verdict for one division under review backpressure."""

    division: str
    admitted: bool
    limit: int
    counts: PendingReviewCounts

    def reason(self) -> str:
        """Format a one-line explanation for logs and queue holds."""
        if self.limit == 0:
            return f"review backpressure disabled for {self.division}"
        c = self.counts
        state = "ok for" if self.admitted else "held"
        return (
            f"review backpressure {state} {self.division}: "
            f"{c.total}/{self.limit} pending "
            f"(done_unmerged={c.done_unmerged}, in_flight={c.in_flight}, "
            f"open_briefs={c.open_review_briefs})"
        )


def _config_path(path: Path | None) -> Path:
    if path is not None:
        return path
    root = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(root).expanduser() if root else Path.home() / ".config"
    return base / "agent-ops" / "config.toml"


def _division_overrides(section: Mapping[str, object]) -> dict[str, int]:
    overrides: dict[str, int] = {}
    if is_dict(nested := section.get("divisions")):
        for div, val in nested.items():
            if div.strip() and (limit := _non_neg_int(val)) is not None:
                overrides[div.strip()] = limit
    for key, sub in section.items():
        if (
            key not in {"max_pending_review", "divisions"}
            and key.strip()
            and is_dict(sub)
            and (limit := _non_neg_int(sub.get("max_pending_review"))) is not None
        ):
            overrides[key.strip()] = limit
    return overrides


def load_config(path: Path | None = None) -> BackpressureConfig:
    """Parse ``[backpressure]`` settings from ``config.toml``."""
    try:
        parsed = tomllib.loads(_config_path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return BackpressureConfig()
    section = parsed.get("backpressure")
    if not is_dict(section):
        return BackpressureConfig()
    val = _non_neg_int(section.get("max_pending_review"))
    default = DEFAULT_MAX_PENDING_REVIEW if val is None else val
    return BackpressureConfig(default, _division_overrides(section))


def count_pending_review(
    division: str, *, state_dir: Path | None = None
) -> PendingReviewCounts:
    """Count done-but-unmerged worktrees, in-flight builds, and open review briefs."""
    done, in_flight, open_briefs = read_pending_counts(division, state_dir)
    return PendingReviewCounts(done, in_flight, open_briefs)


def check_backpressure(
    division: str,
    *,
    config_path: Path | None = None,
    state_dir: Path | None = None,
    config: BackpressureConfig | None = None,
) -> BackpressureVerdict:
    """Evaluate whether ``division`` is under its ``max_pending_review`` cap."""
    cfg = load_config(config_path) if config is None else config
    limit = cfg.limit_for(division)
    counts = count_pending_review(division, state_dir=state_dir)
    return BackpressureVerdict(
        division, limit == 0 or counts.total < limit, limit, counts
    )
