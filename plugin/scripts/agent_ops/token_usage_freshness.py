"""Private, expendable file generations for token-usage session refreshes."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, final

from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.token_usage_types import SessionRecord

from agent_ops.token_usage_stamps import LIMIT as _LIMIT
from agent_ops.token_usage_stamps import bounded_snapshot as _bounded_snapshot
from agent_ops.token_usage_stamps import canonical_transcript as _canonical_transcript
from agent_ops.token_usage_stamps import entry_matches as _entry_matches
from agent_ops.token_usage_stamps import file_stamp as _file_stamp
from agent_ops.token_usage_stamps import rank as _rank
from agent_ops.token_usage_stamps import transcript_stamp as _source_stamp

_MAX_ENTRIES = 4096


def _cache_path(root: Path) -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    key = hashlib.sha256(os.fsencode(str(root.absolute()))).hexdigest()
    return base / "agent-ops" / "token-usage" / f"{key}.json"


@final
class Freshness:
    """Skip unchanged old sessions without storing transcript turns in the cache."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = _cache_path(root)
        self.old = JsonObject()
        self.new = JsonObject()
        self.reading: list[int] = []
        self.skipped: set[tuple[str, str]] = set()
        try:
            if (
                self._private()
                and self.path.is_file()
                and not self.path.is_symlink()
                and self.path.stat().st_size <= _LIMIT
            ):
                data = loads_object(self.path.read_text(encoding="utf-8"))
                rows = None if data is None else data.get("sessions")
                if (
                    data is not None
                    and data.get("version") == 1
                    and isinstance(rows, JsonObject)
                ):
                    self.old = rows
        except (OSError, ValueError, RecursionError):
            pass

    def _private(self) -> bool:
        directory = self.path.parent
        if directory.resolve() != directory:
            return False
        info = directory.stat()
        return info.st_uid == os.getuid() and not info.st_mode & 0o077

    def old_before(self, session: Path, cutoff: float) -> bool:
        """Whether the same verified source cannot affect this report window."""
        entry = self.old.get(str(session.absolute()))
        if not isinstance(entry, JsonObject):
            return False
        logical = entry.get("logical")
        updated = entry.get("updated_at")
        if (
            not isinstance(logical, str)
            or isinstance(updated, bool)
            or not isinstance(updated, (int, float))
        ):
            return False
        host = entry.get("host")
        if not isinstance(host, str) or updated >= cutoff:
            return False
        matched = _entry_matches(entry, session, Path(logical), host, float(updated))
        if matched:
            self.skipped.add((host, str(_canonical_transcript(Path(logical), host))))
        return matched

    def skipped_binding(
        self, host: str, transcript: Path, updated_at: float, cutoff: float
    ) -> bool:
        """Avoid reparsing a binding already skipped by its exact old session."""
        canonical = _canonical_transcript(transcript, host)
        return updated_at < cutoff and (host, str(canonical)) in self.skipped

    def begin_read(self, session: Path) -> None:
        self.reading = _file_stamp(session)

    def current(self, session: Path, transcript: Path, record: SessionRecord) -> bool:
        entry = self.old.get(str(session.absolute()))
        return (
            isinstance(entry, JsonObject)
            and entry.get("derived") is not True
            and _entry_matches(
                entry, session, transcript, record.host, record.updated_at
            )
        )

    def known(self, session: Path) -> bool:
        entry = self.old.get(str(session.absolute()))
        return isinstance(entry, JsonObject) and entry.get("session") == self.reading

    @staticmethod
    def source(transcript: Path) -> tuple[str, list[int]] | None:
        return _source_stamp(transcript)

    def remember(
        self,
        files: tuple[Path, Path],
        record: SessionRecord,
        before: tuple[str, list[int]] | None,
        *,
        derived: bool = False,
    ) -> None:
        session, transcript = files
        canonical = _canonical_transcript(transcript, record.host)
        source = _source_stamp(canonical)
        stamp = _file_stamp(session)
        if source is None or source != before or not stamp or stamp != self.reading:
            return
        physical, source_generation = source
        self.new[str(session.absolute())] = JsonObject(
            session=stamp,
            host=record.host,
            logical=str(transcript),
            derived=derived,
            source=physical,
            stamp=source_generation,
            updated_at=record.updated_at,
        )

    def publish(self) -> None:
        rows = self.old.copy()
        rows.update(self.new)
        sessions = (self.root / "sessions").absolute()
        present: list[tuple[str, JsonObject]] = []
        for key, entry in rows.items():
            if not isinstance(entry, JsonObject):
                continue
            candidate = Path(key)
            if candidate.parent == sessions and candidate.is_file():
                present.append((key, entry))
        if not self.new and len(present) == len(self.old):
            return
        ranked = sorted(present, key=_rank, reverse=True)
        kept = ranked[:_MAX_ENTRIES]
        final_rows = JsonObject(kept)
        if final_rows == self.old:
            return
        try:
            data = _bounded_snapshot(kept)
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not self._private():
                return
            with tempfile.NamedTemporaryFile(
                dir=self.path.parent, delete=False
            ) as stream:
                temp = Path(stream.name)
                try:
                    os.fchmod(stream.fileno(), 0o600)
                    _ = stream.write(data)
                    stream.flush()
                    _ = temp.replace(self.path)
                finally:
                    temp.unlink(missing_ok=True)
        except OSError:
            return
