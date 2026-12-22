"""Check the overnight switch threshold using the Agent Quota environment."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from agent_quota.quota_picker.limits import load_limits
from agent_quota.quota_picker.score import STALE_AFTER, primary_weekly, session_windows
from agent_quota.tmp_cleanup.paths import default_paths

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_quota.quota_picker.limits import Limit, SelectableAgent
    from agent_quota.tmp_cleanup.paths import Paths

THRESHOLD = 0.95


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("timestamp requires a timezone")
    return parsed


class _Options(argparse.Namespace):
    until: datetime | None = None
    verified_grok_model: str = ""


def _options(argv: Sequence[str]) -> _Options:
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument(
        "--until", type=_timestamp, required=True, help="overnight cutoff"
    )
    _ = parser.add_argument(
        "--verified-grok-model",
        default="",
        help="exact slug from the successful authenticated probe",
    )
    return parser.parse_args(argv, namespace=_Options())


def _windows(paths: Paths, agent: SelectableAgent, now: datetime) -> tuple[Limit, ...]:
    limits = load_limits(paths.cache_dir, agent, usage_dir=paths.usage_dir)
    if limits is None or not now - STALE_AFTER <= limits.fetched_at <= now:
        return ()
    weekly = primary_weekly(limits)
    sessions = session_windows(limits)
    primary = (*sessions, weekly) if weekly is not None else sessions
    return tuple(
        window for window in primary if window.resets_at > now and 0 <= window.used <= 1
    )


def _blocked(reason: str) -> int:
    print(reason, file=sys.stderr)
    return 2


def main(argv: Sequence[str], paths: Paths, now: datetime) -> int:
    """Report whether the current quota permits the overnight switch."""
    opts = _options(argv)
    if opts.until is None or now >= opts.until:
        return _blocked("The overnight authorization has expired.")
    windows = _windows(paths, "codex", now)
    if not windows:
        return _blocked("Codex has no fresh primary quota window.")
    limiter = max(windows, key=lambda window: window.used)
    print(f"Codex limiting window: {limiter.label}, {limiter.used:.2%} used.")
    if limiter.used < THRESHOLD:
        return 0
    model = opts.verified_grok_model.strip()
    if not model:
        return _blocked(
            "Supply the exact Grok model slug from a successful authenticated probe."
        )
    grok = _windows(paths, "grok", now)
    if not grok or any(window.used >= 1 for window in grok):
        return _blocked("Grok needs fresh primary quota and remaining capacity.")
    expires = min(opts.until, *(window.resets_at for window in grok))
    print(f"Quota threshold met for Grok {model} until {expires.isoformat()}.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:], default_paths(), datetime.now(UTC)))
    except (OSError, ValueError) as error:
        sys.exit(_blocked(str(error)))
