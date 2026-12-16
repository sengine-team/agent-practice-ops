"""Recognize agy executor failures directly above an empty composer."""

from __future__ import annotations

import re

_AGY_ERROR = re.compile(r"(?:> )?⚠ agent executor error:.*", re.IGNORECASE)
_AGY_API = re.compile(r"(?:> )?⚠\ufe0f? .+ \(code [45][0-9]{2}\):.*")
_AGY_EXHAUSTED = re.compile(r"Output retries exhausted after \d+ attempts?\.?")
_AGY_ERROR_ID = re.compile(r"Error ID: [\w-]+")
_AGY_GENERATION_ERROR = "agy-generation-error"


def _divider(line: str) -> bool:
    return bool(line) and set(line) == {"─"}


def _report(screen: str) -> list[str]:
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    if len(lines) < 5 or not lines[-1].startswith("? for shortcuts"):
        return []
    above, composer, below = lines[-4:-1]
    if composer != ">" or not (_divider(above) and _divider(below)):
        return []
    return lines[:-4]


def fingerprint(screen: str) -> str:
    """Identify the current agy error, ignoring changing error IDs and retry counts."""
    report = _report(screen)
    if report and _AGY_ERROR_ID.fullmatch(report[-1]):
        report.pop()
    if not report:
        return ""
    if _AGY_EXHAUSTED.fullmatch(report[-1]) and (
        len(report) == 1
        or _divider(report[-2])
        or any(
            _AGY_ERROR.fullmatch(line) or _AGY_API.fullmatch(line)
            for line in report[-4:-1]
        )
    ):
        return _AGY_GENERATION_ERROR
    banner = report[-1]
    if _AGY_API.fullmatch(banner) or (
        _AGY_ERROR.fullmatch(banner) and "generation error" in banner.casefold()
    ):
        return _AGY_GENERATION_ERROR
    return ""


def has_completed_output(screen: str) -> bool:
    """Require output at the composer before treating a later done turn as recovery."""
    report = _report(screen)
    if not report:
        return False
    last = report[-1]
    return not last.startswith(
        (">", "⚠", "Error ID:", "Output retries exhausted")
    ) and not _divider(last)
