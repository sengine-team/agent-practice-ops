"""Sign-in states, the per-provider result, and the rules that pick a state."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class State(StrEnum):
    """One cell of the auth matrix."""

    OK = "ok"
    REFRESHABLE = "refreshable"
    EXPIRING = "expiring"
    SIGN_IN_REQUIRED = "sign_in_required"
    UNKNOWN = "unknown"
    UNAVAILABLE = "unavailable"
    UNREACHABLE = "unreachable"


EXPIRY_WARNING = timedelta(days=7)
PROVIDERS = ("codex", "claude", "antigravity", "grok")
ALARM_STATES = frozenset({State.SIGN_IN_REQUIRED, State.EXPIRING})


@dataclass(frozen=True)
class ProviderAuth:
    """A provider's state on one host, with a short evidence label and no secrets."""

    provider: str
    state: State
    evidence: str
    expires_at: datetime | None = None


@dataclass(frozen=True)
class TokenEvidence:
    """What a credential file shows, reduced to presence flags and expiries."""

    access: bool
    refresh: bool
    access_expiry: datetime | None = None
    session_expiry: datetime | None = None


def session_state(expiry: datetime, now: datetime) -> State:
    """Map a known session expiry to ``sign_in_required``, ``expiring`` or ``ok``."""
    if expiry <= now:
        return State.SIGN_IN_REQUIRED
    return State.EXPIRING if expiry - now <= EXPIRY_WARNING else State.OK


def token_state(token: TokenEvidence, now: datetime) -> State:
    """Apply the plan's state table to one credential file's evidence."""
    if not token.access and not token.refresh:
        return State.SIGN_IN_REQUIRED
    if token.session_expiry is not None:
        return session_state(token.session_expiry, now)
    live = token.access and (token.access_expiry is None or token.access_expiry > now)
    if live:
        return State.OK
    return State.REFRESHABLE if token.refresh else State.SIGN_IN_REQUIRED


def parse_time(raw: object) -> datetime | None:
    """Read an ISO 8601 string or epoch seconds or milliseconds as an aware time."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        seconds = raw / 1000 if raw > 1e11 else raw
        return datetime.fromtimestamp(seconds).astimezone()
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()
