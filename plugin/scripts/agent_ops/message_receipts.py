from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
import tomllib
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeGuard

from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Generator
    from contextlib import AbstractContextManager

type ReceiptState = Literal["pending", "held", "delivered", "failed"]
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


@dataclass(frozen=True)
class ReceiptUpdate:
    state: ReceiptState | None = None
    escalation_state: EscalationState | None = None
    detail: str | None = None
    division: str | None = None


DEFAULT_TIMEOUT_MINUTES = 10
RECEIPT_STATES: tuple[ReceiptState, ...] = ("pending", "held", "delivered", "failed")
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


def _xdg_path(env_var: str, fallback_dir: str, *parts: str) -> Path:
    raw = os.environ.get(env_var)
    base = (
        Path(raw) if raw else Path(os.environ.get("HOME") or Path.home()) / fallback_dir
    )
    return base.joinpath(*parts)


def receipts_dir(root: Path | None = None) -> Path:
    return (
        _xdg_path("XDG_STATE_HOME", ".local/state", "agent-ops")
        if root is None
        else root
    ) / "messages"


@contextlib.contextmanager
def file_lock(path: Path) -> Generator[None]:
    lock = path.with_name(f"{path.name}.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        os.fchmod(fd, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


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
    source = host_file() if path is None else path
    try:
        parsed: dict[str, object] = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return DEFAULT_TIMEOUT_MINUTES
    raw = parsed.get("message")
    value = raw.get("timeout_minutes", DEFAULT_TIMEOUT_MINUTES) if _is_table(raw) else 0
    return (
        DEFAULT_TIMEOUT_MINUTES
        if isinstance(value, bool) or not isinstance(value, int) or value < 1
        else value
    )


def new_id(target: str, subject: str, created_at: float, body: str = "") -> str:
    digest = sha256(f"{target}\n{subject}\n{body}\n{created_at}".encode()).hexdigest()
    return f"m-{digest[:16]}"


def open_receipt(
    draft: NewReceipt,
    *,
    now: float | None = None,
    root: Path | None = None,
    receipt_id: str = "",
) -> MessageReceipt:
    existing = load_receipt(receipt_id, root=root) if receipt_id else None
    if existing is not None:
        return existing
    moment = time.time() if now is None else now
    ident = receipt_id or new_id(draft.target, draft.subject, moment, draft.body)
    receipt = MessageReceipt(
        ident,
        draft.target,
        draft.subject,
        draft.body,
        draft.kind,
        moment,
        draft.delivery_mode,
        "pending",
        draft.timeout,
        "none",
    )
    return save_receipt(receipt, root=root)


def send_lock(
    receipt_id: str, root: Path | None = None
) -> AbstractContextManager[None]:
    return file_lock(receipts_dir(root) / f"{receipt_id}.send")


def save_receipt(
    receipt: MessageReceipt, *, root: Path | None = None
) -> MessageReceipt:
    path = receipts_dir(root) / f"{receipt.id}.json"
    with file_lock(path):
        live = load_receipt(receipt.id, root=root)
        stored = receipt
        if live is not None:
            if live.state == "delivered":
                stored = replace(stored, state="delivered")
            if ESCALATION_STATES.index(live.escalation_state) > ESCALATION_STATES.index(
                stored.escalation_state
            ):
                stored = replace(stored, escalation_state=live.escalation_state)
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
    found = [
        item
        for path in sorted(folder.glob("*.json"))
        if (item := _read_receipt(path)) is not None
    ]
    return tuple(sorted(found, key=lambda item: item.created_at))


def update_receipt(
    receipt: MessageReceipt, change: ReceiptUpdate, *, root: Path | None = None
) -> MessageReceipt:
    state = (
        "delivered" if receipt.state == "delivered" else change.state or receipt.state
    )
    updated = replace(
        receipt,
        state=state,
        escalation_state=change.escalation_state or receipt.escalation_state,
        detail=receipt.detail if change.detail is None else change.detail,
        division=change.division or receipt.division,
    )
    return save_receipt(updated, root=root)


def undelivered(receipt: MessageReceipt) -> bool:
    return receipt.state in {"pending", "held", "failed"}


def stale(receipt: MessageReceipt, now: float) -> bool:
    return (
        undelivered(receipt)
        and now - receipt.created_at >= receipt.timeout_minutes * 60
    )


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)
