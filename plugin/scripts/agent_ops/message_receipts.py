from __future__ import annotations

import json
import os
import tempfile
import time
import tomllib
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeGuard

from agent_ops import briefs
from agent_ops.jsontypes import loads_object
from agent_ops.message import MessagePriority, priority_rank
from agent_ops.message_receipt_time import settle

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

type ReceiptState = Literal["pending", "held", "delivered", "failed", "expired"]
type EscalationState = Literal["none", "retried", "leader", "owner"]
type DeliveryMode = Literal["idle-only", "force"]


@dataclass(frozen=True)
class NewReceipt:
    target: str
    subject: str
    body: str
    kind: str
    delivery_mode: DeliveryMode
    timeout: int
    priority: MessagePriority = "normal"


@dataclass(frozen=True)
class ReceiptUpdate:
    state: ReceiptState | None = None
    escalation_state: EscalationState | None = None
    detail: str | None = None
    division: str | None = None
    status: str | None = None


DEFAULT_TIMEOUT_MINUTES = 10
ESCALATION_STATES: tuple[EscalationState, ...] = ("none", "retried", "leader", "owner")
DELIVERY_MODES: tuple[DeliveryMode, ...] = ("idle-only", "force")


@dataclass(frozen=True)
class MessageReceipt:
    id: str
    target: str
    subject: str
    body: str
    kind: str
    created_at: float
    delivery_mode: DeliveryMode
    state: ReceiptState
    timeout_minutes: int
    escalation_state: EscalationState
    division: str = "oversee"
    detail: str = ""
    status: str = ""
    priority: MessagePriority = "normal"
    delivered_at: float = 0.0  # 0 when undelivered, or stored before this field


def _xdg_path(env_var: str, fallback_dir: str, *parts: str) -> Path:
    raw = os.environ.get(env_var)
    base = (
        Path(raw) if raw else Path(os.environ.get("HOME") or Path.home()) / fallback_dir
    )
    return base.joinpath(*parts)


def receipts_dir(root: Path | None = None) -> Path:
    base = (
        _xdg_path("XDG_STATE_HOME", ".local/state", "agent-ops")
        if root is None
        else root
    )
    return base / "messages"


file_lock = briefs.file_lock


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        Path(temp).chmod(0o644)
        Path(temp).replace(path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def host_file() -> Path:
    return _xdg_path("XDG_CONFIG_HOME", ".config", "agent-practice", "host.toml")


def timeout_minutes(flag: int = 0, path: Path | None = None) -> int:
    if flag > 0:
        return flag
    src = host_file() if path is None else path
    try:
        parsed: dict[str, object] = tomllib.loads(src.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return DEFAULT_TIMEOUT_MINUTES
    raw = parsed.get("message")
    val = raw.get("timeout_minutes", DEFAULT_TIMEOUT_MINUTES) if _is_table(raw) else 0
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        return DEFAULT_TIMEOUT_MINUTES
    return val


def new_id(target: str, subject: str, created_at: float, body: str = "") -> str:
    digest = sha256(f"{target}\n{subject}\n{body}\n{created_at}".encode()).hexdigest()
    return f"m-{digest[:16]}"


def open_receipt(
    d: NewReceipt,
    *,
    now: float | None = None,
    root: Path | None = None,
    receipt_id: str = "",
) -> MessageReceipt:
    if receipt_id and (existing := load_receipt(receipt_id, root=root)) is not None:
        return existing
    moment = time.time() if now is None else now
    ident = receipt_id or new_id(d.target, d.subject, moment, d.body)
    rec = MessageReceipt(
        ident,
        d.target,
        d.subject,
        d.body,
        d.kind,
        moment,
        d.delivery_mode,
        "pending",
        d.timeout,
        "none",
        priority=d.priority,
    )
    return save_receipt(rec, root=root)


def send_lock(
    receipt_id: str, root: Path | None = None
) -> AbstractContextManager[None]:
    return file_lock(receipts_dir(root) / f"{receipt_id}.send")


def save_receipt(rec: MessageReceipt, *, root: Path | None = None) -> MessageReceipt:
    path = receipts_dir(root) / f"{rec.id}.json"
    with file_lock(path):
        live = load_receipt(rec.id, root=root)
        stored = rec
        if live is not None:
            if live.state == "expired":
                return live
            esc_i = ESCALATION_STATES.index
            if esc_i(live.escalation_state) > esc_i(stored.escalation_state):
                stored = replace(stored, escalation_state=live.escalation_state)
        stored = settle(stored, live)
        atomic_write(path, json.dumps(asdict(stored), separators=(",", ":")) + "\n")
        return stored


def _read_receipt(path: Path) -> MessageReceipt | None:
    from agent_ops.message_receipt_parse import from_raw

    try:
        return from_raw(loads_object(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError):
        return None


def load_receipt(receipt_id: str, *, root: Path | None = None) -> MessageReceipt | None:
    path = receipts_dir(root) / f"{receipt_id}.json"
    return _read_receipt(path) if path.is_file() else None


def list_receipts(*, root: Path | None = None) -> tuple[MessageReceipt, ...]:
    folder = receipts_dir(root)
    if not folder.is_dir():
        return ()
    found = [it for p in sorted(folder.glob("*.json")) if (it := _read_receipt(p))]
    return tuple(
        sorted(found, key=lambda item: (priority_rank(item.priority), item.created_at))
    )


def update_receipt(
    rec: MessageReceipt, chg: ReceiptUpdate, *, root: Path | None = None
) -> MessageReceipt:
    state = "delivered" if rec.state == "delivered" else chg.state or rec.state
    upd = replace(
        rec,
        state=state,
        escalation_state=chg.escalation_state or rec.escalation_state,
        detail=rec.detail if chg.detail is None else chg.detail,
        division=chg.division or rec.division,
        status=rec.status if chg.status is None else chg.status,
    )
    return save_receipt(upd, root=root)


def undelivered(receipt: MessageReceipt) -> bool:
    return (
        receipt.state in {"pending", "held", "failed"}
        and receipt.status != "target-gone"
    )


def stale(rec: MessageReceipt, now: float) -> bool:
    return undelivered(rec) and now - rec.created_at >= rec.timeout_minutes * 60


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)
