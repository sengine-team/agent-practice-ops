"""Wake pointer files."""

from __future__ import annotations

import contextlib
import fcntl
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import handoffs

if TYPE_CHECKING:
    from collections.abc import Collection, Generator
    from contextlib import AbstractContextManager


def _pointer_dir(state_dir: Path | None) -> Path:
    folder = handoffs.handoffs_dir(state_dir) / "pointers"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def pointer_mark(recipient: str, state_dir: Path | None = None) -> Path:
    """Return the file that marks ``recipient`` as owed one desk pointer."""
    return _pointer_dir(state_dir) / f"{recipient}.pointer"


def pointer_request(mark: Path) -> tuple[str | None, str]:
    try:
        target, _, realert = mark.read_text(encoding="utf-8").strip().partition("\n")
    except FileNotFoundError:
        return None, ""
    return target, realert


def pointer_queues() -> dict[str, str]:
    """Map each queue still owed one desk pointer to the desk's agent name."""
    from agent_ops import inbox_delivery

    return {
        mark.stem: target
        for mark in sorted(_pointer_dir(None).glob("*.pointer"))
        if inbox_delivery.pointer_allowed(mark.stem)
        and (target := pointer_request(mark)[0]) is not None
    }


def notified_mark(recipient: str, state_dir: Path | None = None) -> Path:
    canonical = handoffs.canonical_division(recipient, allow_desk=True)
    return _pointer_dir(state_dir) / f"{canonical}.notified"


@contextmanager
def file_lock(path: Path) -> Generator[None]:
    lock_path = path.with_name(f"{path.name}.lock")
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def pointer_lock(
    recipient: str, state_dir: Path | None = None
) -> AbstractContextManager[None]:
    return file_lock(notified_mark(recipient, state_dir).with_suffix(".pointer"))


def write_atomic(path: Path, text: str) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _ = handle.write(text)
        _ = tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def paused_holds(folder: Path, paused: Collection[str]) -> set[Path]:
    """Marks under ``folder`` that wait only for a paused division's ``resume``."""
    marks: set[Path] = set()
    for held in folder.glob("*.held"):
        # A pointer pass may remove the file after the listing.
        with contextlib.suppress(FileNotFoundError):
            if held.read_text(encoding="utf-8") in paused:
                marks.add(held.with_suffix(".pointer"))
    return marks
