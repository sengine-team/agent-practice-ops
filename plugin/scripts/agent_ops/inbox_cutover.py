"""Select the Oversee inbox pilot and fence its automated wakes."""

from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, Literal

from agent_ops import paths

OVERSEE = "oversee"
JOURNAL = ".oversee-inbox-migration"

type CutoverMode = Literal["legacy", "hold", "inbox", "invalid"]

if TYPE_CHECKING:
    from pathlib import Path


class InboxFencedError(ValueError):
    """An unfinished Oversee migration prevents a durable inbox write."""


def mode() -> CutoverMode:
    """Fail closed for Oversee when its selector cannot be read or validated."""
    try:
        raw = tomllib.loads(paths.config_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "legacy"
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return "invalid"
    if "inbox_cutover" not in raw:
        return "legacy"
    table: object = raw["inbox_cutover"]
    if table == {"division": OVERSEE, "mode": "hold"}:
        return "hold"
    if table == {"division": OVERSEE, "mode": "inbox"}:
        return "inbox"
    return "invalid"


def fenced(
    agent: str, *, division: str | None = None, state_dir: Path | None = None
) -> bool:
    """Keep the singleton and its rotation aliases off automated input."""
    return (
        division == OVERSEE or agent == OVERSEE or agent.startswith(f"{OVERSEE}-")
    ) and (mode() != "legacy" or migration_pending(state_dir))


def migration_pending(state_dir: Path | None = None) -> bool:
    """Return whether an Oversee queue migration has not reached its final write."""
    root = paths.state_dir() if state_dir is None else state_dir
    return (root / "handoffs" / JOURNAL).exists()


def require_unfenced_inbox(division: str, state_dir: Path | None) -> None:
    """Fail closed when an Oversee migration journal remains unfinished."""
    if division == OVERSEE and migration_pending(state_dir):
        raise InboxFencedError("Oversee inbox cutover")
