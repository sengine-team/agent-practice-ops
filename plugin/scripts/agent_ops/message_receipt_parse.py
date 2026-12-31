from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import message_receipts as _rcpt
from agent_ops import wake
from agent_ops.commands import CommandResult, Runner
from agent_ops.jsontypes import is_list
from agent_ops.message import normalize_priority
from agent_ops.message_receipt_time import stored_time

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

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
    priority = normalize_priority(raw.get("priority"))
    return _rcpt.MessageReceipt(
        a,
        b,
        c,
        d,
        e,
        float(created),
        mode,
        state,
        timeout,
        esc,
        f,
        g,
        status,
        priority,
        stored_time(raw.get("delivered_at")),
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


def _as_runner(raw: object) -> Runner | None:
    if not callable(raw):
        return None

    def _run(args: Sequence[str]) -> CommandResult:
        out = raw(args)
        if not isinstance(out, CommandResult):
            raise TypeError(f"expected CommandResult, got {type(out).__name__}")
        return out

    return _run


def _hold_bootstrap(
    target: str, subject: str, body: str, opts: wake.WakeOptions, rid: str
) -> wake.WakeResult:
    from agent_ops.message_composer import owner_division

    mins = _rcpt.timeout_minutes(0)
    draft = _rcpt.NewReceipt(target, subject, body, "auto", "idle-only", mins)
    rec = _rcpt.open_receipt(draft, now=opts.now, root=opts.state_dir, receipt_id=rid)
    with _rcpt.send_lock(rec.id, opts.state_dir):
        live = _rcpt.load_receipt(rec.id, root=opts.state_dir) or rec
        if live.state not in {"delivered", "expired"}:
            upd = _rcpt.ReceiptUpdate(
                state="held",
                detail="waiting on startup prompt",
                division=owner_division(target),
            )
            live = _rcpt.update_receipt(live, upd, root=opts.state_dir)
    ok = live.state in {"delivered", "held"}
    detail = live.id if ok else live.detail or live.state
    return wake.WakeResult("queued" if ok else "failed", target, live.state, detail)


def send_worker(
    target: str, subject: str, body: str, opts: wake.WakeOptions
) -> wake.WakeResult:
    from agent_ops import message_delivery
    from agent_ops.message import DeliveryRequest

    rid = wake.keyed_receipt_id(opts.key) if opts.key else ""
    if opts.key.startswith("bootstrap:"):
        return _hold_bootstrap(target, subject, body, opts, rid)
    req = DeliveryRequest(target, subject, body, herdr=_as_runner(opts.herdr))
    sent = message_delivery.send(
        req,
        message_delivery.SendOptions(
            "idle-only", 0, rid, opts.now, opts.state_dir, True
        ),
    )
    ok = sent.receipt_state in {"delivered", "held"}
    detail = sent.receipt_id if ok else sent.result.detail or sent.receipt_state
    return wake.WakeResult(
        "queued" if ok else "failed", target, sent.receipt_state, detail
    )
