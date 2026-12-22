"""Reuse display labels between reports, without caching authority or live state."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, final

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

type Label = tuple[str, str, str]
_LIMIT = 8 * 1024**2


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _stamp(paths: Sequence[Path]) -> str | None:
    parts: list[object] = []
    for path in paths:
        try:
            st = path.stat()
        except FileNotFoundError:
            parts.append([str(path), None])
            continue
        except OSError:
            return None
        parts.append(
            [
                str(path),
                st.st_dev,
                st.st_ino,
                st.st_size,
                st.st_mtime_ns,
                st.st_ctime_ns,
            ]
        )
    return fingerprint(parts)


def _labels(raw: object) -> list[Label] | None:
    if not is_list(raw):
        return None
    out: list[Label] = []
    for line in raw:
        if not is_list(line) or len(line) != 3:
            return None
        kind, name, title = line
        if (
            not isinstance(kind, str)
            or not isinstance(name, str)
            or not isinstance(title, str)
        ):
            return None
        out.append((kind, name, title))
    return out


@final
class DisplayCache:
    def __init__(self, root: Path) -> None:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        self.path = (
            base
            / "agent-ops"
            / "division-status"
            / (fingerprint(str(root.absolute())) + ".json")
        )
        self.old = JsonObject()
        self.new = JsonObject()
        try:
            if (
                self._private()
                and not self.path.is_symlink()
                and self.path.is_file()
                and self.path.stat().st_size <= _LIMIT
            ):
                self.old = loads_object(self.path.read_text()) or JsonObject()
        except (OSError, ValueError, RecursionError):
            pass

    def _private(self) -> bool:
        folder = self.path.parent
        st = folder.stat()
        return (
            folder.resolve() == folder
            and st.st_uid == os.getuid()
            and not st.st_mode & 0o077
        )

    def labels(
        self,
        key: str,
        paths: Sequence[Path],
        context: str,
        build: Callable[[], list[Label]],
    ) -> list[Label]:
        before = _stamp(paths)
        old = self.old.get(key)
        if (
            before
            and isinstance(old, JsonObject)
            and old.get("stamp") == before
            and old.get("context") == context
        ):
            labels = _labels(old.get("labels"))
            if labels is not None:
                self.new[key] = old
                return labels
        labels = build()
        if before and _stamp(paths) == before:
            self.new[key] = JsonObject(stamp=before, context=context, labels=labels)
        return labels

    def publish(self) -> None:
        if self.new == self.old:
            return
        try:
            blob = json.dumps(self.new, separators=(",", ":")).encode()
            if len(blob) > _LIMIT:
                return
            folder = self.path.parent
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not self._private():
                return
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
                path = Path(stream.name)
                try:
                    _ = stream.write(blob)
                    stream.flush()
                    _ = path.replace(self.path)
                finally:
                    path.unlink(missing_ok=True)
        except OSError:
            return
