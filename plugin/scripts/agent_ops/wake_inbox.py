"""Concise inbox notice labels, consolidated wake summaries, and ``--new`` filtering."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import handoffs, wake_notified

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

_LABEL_MAX = 60
MAX_INLINE_NOTICES = 10


def _unannounced(
    queue: str,
    items: Sequence[handoffs.Handoff],
    realert: str,
    state_dir: Path | None = None,
) -> list[handoffs.Handoff]:
    prior = wake_notified.notified_ids(queue, items, state_dir)
    return [item for item in items if item.id not in prior or item.id == realert]


def arm_pointer(
    queue: str,
    target: str,
    items: Sequence[handoffs.Handoff],
    *,
    state_dir: Path | None = None,
    realert: str = "",
) -> bool:
    """Owe a pointer for unannounced unread work or an explicit re-alert."""
    unread = [item for item in items if item.delivered is None and item.done is None]
    mark = wake_notified.pointer_mark(queue, state_dir)
    with wake_notified.pointer_lock(queue, state_dir):
        if not _unannounced(queue, unread, realert, state_dir):
            return False
        if realert or not mark.exists():
            wake_notified.write_atomic(
                mark, f"{target}\n{realert}" if realert else target
            )
    return True


def _clip(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= _LABEL_MAX else f"{flat[: _LABEL_MAX - 3].rstrip()}..."


def _raw_label(item: handoffs.Handoff) -> str:
    if not item.title.startswith("Message for "):
        return item.title
    lines = [ln.strip() for ln in item.message.splitlines() if ln.strip()]
    bullet = next((ln[2:] for ln in lines if ln.startswith("- ")), "")
    if bullet:
        return bullet.partition(" — ")[0].replace("**", "")
    return lines[0] if lines else item.title


def notice_label(item: handoffs.Handoff) -> str:
    """Return a concise single-line label for an inbox notice."""
    raw = _raw_label(item)
    prefix = handoffs.elevated_prefix(item.priority)
    if prefix and prefix.strip() not in raw:
        raw = f"{prefix}{raw}"
    return _clip(raw)


def format_batch_headline(
    queue: str, items: Sequence[tuple[str, str]], older: int = 0
) -> str:
    """Format one compact single-line summary listing up to 10 inline notices."""
    shown = [
        f"{nid}: {' '.join(lbl.split())}" for nid, lbl in items[:MAX_INLINE_NOTICES]
    ]
    extra = len(items) - MAX_INLINE_NOTICES
    parts = [
        *([f"+{older} older unread"] * (older > 0)),
        *shown,
        *([f"+{extra} more"] * (extra > 0)),
    ]
    kind = "new unread" if older > 0 else "unread"
    return f"{len(items)} {kind} inbox notice(s) for `{queue}` ({'; '.join(parts)})"


def unread_batch(
    recipient: str,
    items: Sequence[handoffs.Handoff] | None = None,
    *,
    realert: str = "",
) -> tuple[tuple[str, ...], str]:
    """Return the IDs and headline for a pointer, including any explicit re-alert."""
    source = handoffs.list_handoffs(recipient, inbox=True) if items is None else items
    ordered = sorted(
        (i for i in source if i.delivered is None and i.done is None),
        key=lambda h: (handoffs.priority_rank(h.priority), -h.created),
    )
    if not ordered:
        return (), ""
    shown = _unannounced(recipient, ordered, realert)
    if not shown:
        return (), ""
    older = len(ordered) - len(shown)
    labeled = tuple((i.id, notice_label(i)) for i in shown)
    prefix = handoffs.elevated_prefix(shown[0].priority)
    headline = format_batch_headline(recipient, labeled, older)
    return tuple(i.id for i in shown), prefix + headline


def queue_pointer_hooks[R](
    queue: str, send: Callable[[R, str, str], str]
) -> tuple[
    Callable[[str], tuple[tuple[str, ...], str]],
    Callable[[R, str, str], str],
]:
    """Return paired ``(unread, prompt)`` callbacks recording ``queue``'s watermark."""
    pending: list[tuple[str, ...]] = []

    def _unread(q: str) -> tuple[tuple[str, ...], str]:
        _, realert = wake_notified.pointer_request(wake_notified.pointer_mark(q))
        batch = unread_batch(q, realert=realert)
        pending[:] = [batch[0]]
        return batch

    def _prompt(runner: R, name: str, body: str) -> str:
        ids = pending[0] if pending else ()
        return wake_notified.prompt_with_watermark(
            queue, ids, lambda: send(runner, name, body)
        )

    return _unread, _prompt


def _queue_state(
    queue: str, cache: dict[str, tuple[dict[str, int], int]]
) -> tuple[dict[str, int], int]:
    if queue not in cache:
        bs = wake_notified.notified_batches(queue)
        cache[queue] = (bs, max(bs.values(), default=0))
    return cache[queue]


def filter_new_notices(
    items: Sequence[handoffs.Handoff], division: str = ""
) -> list[handoffs.Handoff]:
    """Keep unread inbox notices from or since each queue's most recent wake."""
    cache: dict[str, tuple[dict[str, int], int]] = {}
    out: list[handoffs.Handoff] = []
    for item in items:
        q = division or handoffs.canonical_division(item.division, allow_desk=True)
        batches, cur = _queue_state(q, cache)
        b = batches.get(item.id)
        if b is None or (cur > 0 and b == cur):
            out.append(item)
    return out
