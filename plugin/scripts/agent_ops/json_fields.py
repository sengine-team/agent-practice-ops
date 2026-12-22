"""Decoders for optional fields of persisted JSON records."""

from __future__ import annotations

from agent_ops.jsontypes import is_list


def text_entries(raw: object) -> tuple[str, ...]:
    """Decode a stored list of texts, dropping anything not a string."""
    return tuple(item for item in raw if isinstance(item, str)) if is_list(raw) else ()
