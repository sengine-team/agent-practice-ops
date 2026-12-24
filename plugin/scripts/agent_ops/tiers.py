"""Capability tiers, canonical execution modes, and reversibility bounds.

Pure types shared by ``rules``, ``units``, ``workers``,
``hook``, and ``cli`` without crossing module import boundaries.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Tier = Literal["T0-local", "T1", "T2-light", "T2-build", "T3"]
TIERS: tuple[Tier, ...] = ("T0-local", "T1", "T2-light", "T2-build", "T3")
DEFAULT_TIER: Tier = "T2-build"

Mode = Literal[
    "route", "plan", "consult", "research", "intake", "build", "review", "garden"
]
MODES: tuple[Mode, ...] = (
    "route",
    "plan",
    "consult",
    "research",
    "intake",
    "build",
    "review",
    "garden",
)
READ_ONLY_MODES: frozenset[Mode] = frozenset(
    {"consult", "research", "review", "garden"}
)
DEFAULT_MODE: Mode = "build"

DEFAULT_IRREVERSIBILITY = 1
MIN_IRREVERSIBILITY = 0
MAX_IRREVERSIBILITY = 5

_TIER_BY_LOWER: dict[str, Tier] = {tier.lower(): tier for tier in TIERS}
_MODE_BY_LOWER: dict[str, Mode] = {mode.lower(): mode for mode in MODES}


@dataclass(frozen=True)
class TierTarget:
    """One host/model target for a capability tier."""

    kind: str
    cli_args: tuple[str, ...] = ()


def parse_tier(raw: str) -> Tier:
    """Normalize a capability tier string or raise ValueError."""
    found = _TIER_BY_LOWER.get(raw.strip().lower())
    if found is None:
        allowed = ", ".join(TIERS)
        raise ValueError(f"tier must be one of {allowed}, not {raw!r}")
    return found


def parse_mode(raw: str) -> Mode:
    """Normalize a canonical execution mode string or raise ValueError."""
    found = _MODE_BY_LOWER.get(raw.strip().lower())
    if found is None:
        allowed = ", ".join(MODES)
        raise ValueError(f"mode must be one of {allowed}, not {raw!r}")
    return found


def parse_irreversibility(raw: object) -> int:
    """Parse an irreversibility score in 0..5 or raise ValueError."""
    if isinstance(raw, bool):
        raise ValueError(
            f"irreversibility must be 0..{MAX_IRREVERSIBILITY}, not {raw!r}"
        )
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text.isdigit():
            raise ValueError(
                f"irreversibility must be 0..{MAX_IRREVERSIBILITY}, not {raw!r}"
            )
        value = int(text)
    else:
        raise ValueError(
            f"irreversibility must be 0..{MAX_IRREVERSIBILITY}, not {raw!r}"
        )
    if not (MIN_IRREVERSIBILITY <= value <= MAX_IRREVERSIBILITY):
        raise ValueError(
            f"irreversibility must be 0..{MAX_IRREVERSIBILITY}, not {value}"
        )
    return value


def is_read_only_mode(mode: Mode) -> bool:
    """Whether ``mode`` never holds a writable module lease or merge commit."""
    return mode in READ_ONLY_MODES
