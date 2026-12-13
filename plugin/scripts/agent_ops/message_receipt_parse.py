from __future__ import annotations

from agent_ops.message_receipts import (
    DELIVERY_MODES,
    ESCALATION_STATES,
    RECEIPT_STATES,
    MessageReceipt,
)

_KEYS: tuple[tuple[str, str | None], ...] = (
    ("id", None),
    ("target", None),
    ("subject", None),
    ("body", None),
    ("kind", None),
    ("division", "oversee"),
    ("detail", ""),
)


def from_raw(raw: dict[str, object] | None) -> MessageReceipt | None:
    if raw is None:
        return None
    texts = _text_fields(raw)
    created = _created_at(raw.get("created_at"))
    timeout = _timeout_value(raw.get("timeout_minutes"))
    mode, state, esc = (
        raw.get("delivery_mode"),
        raw.get("state"),
        raw.get("escalation_state"),
    )
    if texts is None or created is None or timeout is None:
        return None
    if (
        mode not in DELIVERY_MODES
        or state not in RECEIPT_STATES
        or esc not in ESCALATION_STATES
    ):
        return None
    ident, target, subject, body, kind, division, detail = texts
    return MessageReceipt(
        ident,
        target,
        subject,
        body,
        kind,
        created,
        mode,
        state,
        timeout,
        esc,
        division,
        detail,
    )


def _text_fields(raw: dict[str, object]) -> list[str] | None:
    out: list[str] = []
    for key, default in _KEYS:
        value = raw.get(key, default)
        if not isinstance(value, str):
            return None
        out.append(value)
    return out


def _created_at(value: object) -> float | None:
    return (
        None
        if isinstance(value, bool) or not isinstance(value, (int, float))
        else float(value)
    )


def _timeout_value(value: object) -> int | None:
    return None if isinstance(value, bool) or not isinstance(value, int) else value
