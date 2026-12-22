"""Map one host's probe fields to a ``ProviderAuth`` per provider. Pure functions."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.auth_status.model import (
    ProviderAuth,
    State,
    TokenEvidence,
    parse_time,
    session_state,
    token_state,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

type Fields = Mapping[str, object]


def _absent(provider: str, evidence: str) -> ProviderAuth:
    return ProviderAuth(provider, State.UNAVAILABLE, evidence)


def codex(fields: Fields) -> ProviderAuth:
    """Read ``codex login status`` as reduced by the probe."""
    label = "codex login status"
    status = fields.get("codex")
    if status == "absent":
        return _absent("codex", label)
    if status == "logged_in":
        return ProviderAuth("codex", State.OK, label)
    if status == "logged_out":
        return ProviderAuth("codex", State.SIGN_IN_REQUIRED, label)
    return ProviderAuth("codex", State.UNKNOWN, label)


def claude(fields: Fields, now: datetime) -> ProviderAuth:
    """Read ``claude auth status``; a known login expiry can make it ``expiring``."""
    label = "claude auth status"
    status = fields.get("claude")
    if status == "absent":
        return _absent("claude", label)
    if status == "logged_out":
        return ProviderAuth("claude", State.SIGN_IN_REQUIRED, label)
    if status != "logged_in":
        return ProviderAuth("claude", State.UNKNOWN, label)
    expiry = parse_time(fields.get("claude_expires"))
    state = State.OK if expiry is None else session_state(expiry, now)
    return ProviderAuth("claude", state, label, expiry)


def _flag(fields: Fields, key: str) -> bool:
    return fields.get(key) is True


def antigravity(fields: Fields, now: datetime) -> ProviderAuth:
    """Read Antigravity token presence and access expiry from keyring or file."""
    source = fields.get("agy")
    if source == "absent":
        return _absent("antigravity", "agy on PATH")
    if source == "none":
        return ProviderAuth("antigravity", State.SIGN_IN_REQUIRED, "token file")
    if source not in {"keyring", "file"}:
        return ProviderAuth("antigravity", State.UNKNOWN, "token file")
    expiry = parse_time(fields.get("agy_expiry"))
    token = TokenEvidence(
        _flag(fields, "agy_access"), _flag(fields, "agy_refresh"), expiry
    )
    label = "keyring" if source == "keyring" else "token file"
    return ProviderAuth("antigravity", token_state(token, now), label, expiry)


def grok(fields: Fields, now: datetime) -> ProviderAuth:
    """Read the selected Grok ``auth.json`` entry; several with no selection is unknown."""
    label = "auth.json"
    status = fields.get("grok")
    if status == "absent":
        return _absent("grok", "grok on PATH")
    if status == "none":
        return ProviderAuth("grok", State.SIGN_IN_REQUIRED, label)
    if status != "found":
        return ProviderAuth("grok", State.UNKNOWN, label)
    expiry = parse_time(fields.get("grok_expires"))
    token = TokenEvidence(
        _flag(fields, "grok_key"), _flag(fields, "grok_refresh"), expiry
    )
    return ProviderAuth("grok", token_state(token, now), label, expiry)


def all_providers(fields: Fields, now: datetime) -> tuple[ProviderAuth, ...]:
    """Every provider's result for one host, in ``PROVIDERS`` order."""
    return (
        codex(fields),
        claude(fields, now),
        antigravity(fields, now),
        grok(fields, now),
    )
