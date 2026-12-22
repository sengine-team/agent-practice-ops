"""An expendable preview cache. No cached evidence participates in a write."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import final

from agent_ops import brief_audit_git
from agent_ops.jsontypes import JsonObject, loads_object

_LIMIT = 8 * 1024 * 1024


def _generation(path: Path) -> list[int]:
    try:
        st = path.stat()
    except FileNotFoundError:
        return []
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _inputs(path: Path) -> JsonObject:
    root = path.parent.parent
    names = [
        root / name
        for name in ("merge-holds.json", "decisions.json", "dispatch-worktrees.json")
    ]
    scripts = Path(__file__).parent
    dependencies = [
        scripts / f"{name}.py"
        for name in ("briefs", "brief_records", "consolidate_keys")
    ]
    return JsonObject(
        {
            str(p): _generation(p)
            for p in (
                path,
                *names,
                *sorted((root / "handoffs").glob("*.json")),
                *scripts.glob("brief_audit*.py"),
                *dependencies,
            )
        }
    )


@final
class Preview:
    def __init__(self, source: Path) -> None:
        self.source = source
        self.git = JsonObject()
        self.previous = JsonObject()
        self.inputs = JsonObject()
        home = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        key = hashlib.sha256(os.fsencode(source.absolute())).hexdigest()
        self.path = Path(home) / "agent-ops" / "brief-audit" / f"{key}.json"
        try:
            self.inputs = _inputs(source)
            if (
                not self._private()
                or self.path.is_symlink()
                or self.path.stat().st_size > _LIMIT
            ):
                return
            data = loads_object(self.path.read_text())
            if not data or data.get("version") != 4:
                return
            git = data.get("git")
            report = data.get("report")
            if isinstance(git, JsonObject):
                self.git = git
            if data.get("inputs") == self.inputs and isinstance(report, JsonObject):
                self.previous = report
        except (OSError, ValueError):
            return

    def _private(self) -> bool:
        directory = self.path.parent
        info = directory.stat()
        return (
            directory.resolve() == directory
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077
        )

    def reuse(self) -> JsonObject | None:
        rows = self.previous.get("receipts")
        if not isinstance(rows, JsonObject) or self.previous.get("incomplete"):
            return None
        previous_git = self.git.copy()
        try:
            checked = {
                key: JsonObject(val)
                for key, val in rows.items()
                if isinstance(val, JsonObject)
            }
            brief_audit_git.verify(checked, self.git)
            if checked == rows and _inputs(self.source) == self.inputs:
                if self.git != previous_git:
                    self.save(self.previous)
                return self.previous
        except (KeyError, ValueError, OSError):
            return None
        return None

    def save(self, report: JsonObject) -> None:
        if not self.inputs or report.get("incomplete"):
            return
        try:
            if _inputs(self.source) != self.inputs:
                return
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not self._private():
                return
            data = json.dumps(
                JsonObject(version=4, inputs=self.inputs, git=self.git, report=report),
                separators=(",", ":"),
            ).encode()
            if len(data) > _LIMIT:
                return
            with tempfile.NamedTemporaryFile(
                dir=self.path.parent, delete=False
            ) as stream:
                tmp = Path(stream.name)
                try:
                    _ = stream.write(data)
                    stream.flush()
                    _ = tmp.replace(self.path)
                finally:
                    tmp.unlink(missing_ok=True)
        except OSError:
            return
