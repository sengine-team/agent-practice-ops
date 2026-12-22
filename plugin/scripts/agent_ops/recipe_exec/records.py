"""One recipe record and the limits on its timeout and division."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from agent_ops.recipe_runner.core import Recipe

Status = Literal["queued", "running", "passed", "escalated"]

DEFAULT_TIMEOUT_S = 90 * 60
_MAX_TIMEOUT_S = 6 * 60 * 60


def check_timeout(seconds: float) -> float:
    """Accept a finite duration from one second through six hours."""
    if isinstance(seconds, bool) or not math.isfinite(seconds):
        raise ValueError("timeout must be a finite number of seconds")
    if seconds < 1 or seconds > _MAX_TIMEOUT_S:
        raise ValueError("timeout must be from 1 second through 6 hours")
    return float(seconds)


def as_status(value: str) -> Status:
    """Accept one of the four stored recipe states."""
    if (
        value == "queued"
        or value == "running"
        or value == "passed"
        or value == "escalated"
    ):
        return value
    raise ValueError(f"recipes.json status {value!r} is unknown")


def check_division(name: str) -> str:
    """Accept one nonempty division name."""
    stripped = name.strip()
    if not stripped or "\n" in name or "\r" in name:
        raise ValueError("division must be one nonempty line")
    return stripped


@dataclass(frozen=True)
class Record:
    """One queued or finished recipe."""

    id: str
    repo: str
    expected_sha: str
    argv: tuple[str, ...]
    division: str
    timeout_s: float
    status: Status
    created: float
    started: float | None
    log_path: str
    brief_id: str
    dispatch_id: str

    def recipe(self) -> Recipe:
        return Recipe(self.repo, self.expected_sha, self.argv)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "repo": self.repo,
            "expected_sha": self.expected_sha,
            "argv": list(self.argv),
            "division": self.division,
            "timeout_s": self.timeout_s,
            "status": self.status,
            "created": self.created,
            "started": self.started,
            "log_path": self.log_path,
            "brief_id": self.brief_id,
            "dispatch_id": self.dispatch_id,
        }


@dataclass(frozen=True)
class Claim:
    """A recipe this pass should run, or escalate because it already ran too long."""

    record: Record
    overdue: bool
