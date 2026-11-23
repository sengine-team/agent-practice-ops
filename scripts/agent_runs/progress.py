"""Detect real progress: code commits and progress files that gain lines.

``progress_stamp`` returns the time of the latest progress and a fingerprint.
The fingerprint changes only on real progress, so a caller compares it with
the one it stored last time:

- A commit counts when it changes a tracked file outside ``.superpowers/``,
  ``docs/`` and files named ``progress*``. Empty and docs-only commits don't.
- A progress file counts when its content hash changes and it gains lines.
  Touching it, or rewriting it without adding lines, doesn't.

Each repo costs one bounded ``git log`` call. A progress file is read only
when its modification time or size changed since the last call; what was seen
is cached in the state folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agent_runs import paths
from agent_runs.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from agent_runs.declare import Run

GIT_TIMEOUT_SECONDS = 2.0
RECENT_COMMITS = 30
EXCLUDED_DIRS = (".superpowers/", "docs/")
PROGRESS_GLOBS = (
    ".superpowers/overnight/*/progress.md",
    ".superpowers/overnight/*/inventory.tsv",
    ".superpowers/sdd/*/progress.md",
)
FILE_MODE = 0o644


@dataclass
class _Seen:
    """What a progress file looked like at the last call."""

    mtime_ns: int
    size: int
    digest: str
    lines: int
    mark: str  # digest at the last growth; only this enters the fingerprint
    marked: float  # modification time at the last growth


def _cache_file() -> Path:
    return paths.state_dir() / "progress-files.json"


def _int(entry: dict[object, object], key: str) -> int:
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(key)
    return value


def _float(entry: dict[object, object], key: str) -> float:
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(key)
    return float(value)


def _word(entry: dict[object, object], key: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str):
        raise ValueError(key)
    return value


def _load_cache() -> dict[str, _Seen]:
    try:
        raw: object = json.loads(_cache_file().read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log_event("state-reset", what="progress-cache", error=str(exc))
        return {}
    if not isinstance(raw, dict):
        return {}
    cache: dict[str, _Seen] = {}
    for key, value in cast("dict[object, object]", raw).items():
        if not isinstance(key, str) or not isinstance(value, dict):
            continue
        entry = cast("dict[object, object]", value)
        try:
            cache[key] = _Seen(
                mtime_ns=_int(entry, "mtime_ns"),
                size=_int(entry, "size"),
                digest=_word(entry, "digest"),
                lines=_int(entry, "lines"),
                mark=_word(entry, "mark"),
                marked=_float(entry, "marked"),
            )
        except ValueError:
            continue
    return cache


def _save_cache(cache: dict[str, _Seen]) -> None:
    """Write the cache atomically, readable by every uid that reads state."""
    path = _cache_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(
        {key: asdict(seen) for key, seen in cache.items()}, sort_keys=True
    )
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        Path(temp).chmod(FILE_MODE)
        Path(temp).replace(path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _counts_as_code(name: str) -> bool:
    if name.startswith(EXCLUDED_DIRS):
        return False
    return not name.rsplit("/", 1)[-1].startswith("progress")


def _latest_code_commit(repo: str) -> tuple[float, str] | None:
    """Time and hash of the newest recent commit that changed code, or None."""
    command = [
        "git",
        "-C",
        repo,
        "-c",
        "core.quotePath=false",
        "log",
        f"-n{RECENT_COMMITS}",
        "--format=%x00%H %ct",
        "--name-only",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log_event("progress-git-error", repo=repo, error=str(exc))
        return None
    if result.returncode != 0:  # not a repo, or no commits yet
        return None
    for block in result.stdout.split("\0")[1:]:
        head, _, files = block.partition("\n")
        sha, _, stamp = head.partition(" ")
        if any(_counts_as_code(name) for name in files.splitlines() if name):
            try:
                return float(stamp), sha
            except ValueError:
                return None
    return None


def _progress_files(run: Run, repos: Sequence[str]) -> Iterator[Path]:
    for repo in repos:
        root = Path(repo)
        for pattern in PROGRESS_GLOBS:
            yield from sorted(root.glob(pattern))
        for named in run.progress:
            path = Path(named)
            if not path.is_absolute():
                yield root / path
    for named in run.progress:
        path = Path(named)
        if path.is_absolute():
            yield path


def _look(path: Path, seen: _Seen | None) -> _Seen | None:
    """The file's current entry; ``mark`` moves only when it gained lines."""
    try:
        stat = path.stat()
        if seen is not None and (stat.st_mtime_ns, stat.st_size) == (
            seen.mtime_ns,
            seen.size,
        ):
            return seen
        data = path.read_bytes()
    except OSError:
        return None
    digest = hashlib.sha256(data).hexdigest()
    lines = len(data.splitlines())
    if seen is None or (digest != seen.digest and lines > seen.lines):
        mark, marked = digest, stat.st_mtime
    else:
        mark, marked = seen.mark, seen.marked
    return _Seen(stat.st_mtime_ns, stat.st_size, digest, lines, mark, marked)


def progress_stamp(run: Run, repos: Sequence[str]) -> tuple[float, str]:
    """The latest progress time and a fingerprint of all progress so far.

    Returns ``(0.0, "")`` when nothing counts. Never raises for git or file
    trouble; a repo that fails contributes nothing.
    """
    parts: list[str] = []
    latest = 0.0
    for repo in dict.fromkeys(repos):
        commit = _latest_code_commit(repo)
        if commit is not None:
            latest = max(latest, commit[0])
            parts.append(f"commit {repo} {commit[1]}")
    cache = _load_cache()
    changed = False
    for path in dict.fromkeys(_progress_files(run, repos)):
        key = str(path)
        before = cache.get(key)
        now = _look(path, before)
        if now is None:
            continue
        if now != before:
            cache[key] = now
            changed = True
        latest = max(latest, now.marked)
        parts.append(f"file {key} {now.mark}")
    if changed:
        try:
            _save_cache(cache)
        except OSError as exc:
            log_event("progress-cache-error", error=str(exc))
    if not parts:
        return 0.0, ""
    fingerprint = hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()[:16]
    return latest, fingerprint
