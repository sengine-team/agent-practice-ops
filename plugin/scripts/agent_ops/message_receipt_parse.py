from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import message_receipts as _rcpt
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.message_receipts import MessageReceipt

_KEYS = ("id", "target", "subject", "body", "kind")


def from_raw(raw: dict[str, object] | None) -> MessageReceipt | None:
    if raw is None:
        return None
    texts = [
        *(raw.get(k) for k in _KEYS),
        raw.get("division", "oversee"),
        raw.get("detail", ""),
        raw.get("status", ""),
    ]
    if not all(isinstance(v, str) for v in texts):
        return None
    created, timeout = raw.get("created_at"), raw.get("timeout_minutes")
    if isinstance(created, bool) or not isinstance(created, int | float):
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, int):
        return None
    mode, state, esc = (
        raw.get("delivery_mode"),
        raw.get("state"),
        raw.get("escalation_state"),
    )
    if (
        mode not in _rcpt.DELIVERY_MODES
        or state not in ("pending", "held", "delivered", "failed", "expired")
        or esc not in _rcpt.ESCALATION_STATES
    ):
        return None
    a, b, c, d, e, f, g, status = (str(v) for v in texts)
    return _rcpt.MessageReceipt(
        a, b, c, d, e, float(created), mode, state, timeout, esc, f, g, status
    )


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _str_val(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def offload_herdr_machines(path: Path | None = None) -> tuple[tuple[str, str], ...]:
    """Return ``(host_name, herdr_machine)`` pairs from ``host.toml``, enabled first."""
    source = _rcpt.host_file() if path is None else path
    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8")).get("offload")
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return ()
    if not is_list(raw):
        return ()
    rows = [
        (
            it.get("enabled", True) is not False,
            _str_val(it.get("name")),
            _str_val(it.get("herdr_machine")),
        )
        for it in raw
        if _is_table(it)
    ]
    return (
        *((n, m) for ok, n, m in rows if ok and m),
        *((n, m) for ok, n, m in rows if not ok and m),
    )


def bind_machine(herdr: Runner, machine: str) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        return herdr(["--machine", machine, *args])

    return run


def match_machine(key: str, machines: Sequence[tuple[str, str]]) -> str:
    return next((m for name, m in machines if key in {name, m}), "")
