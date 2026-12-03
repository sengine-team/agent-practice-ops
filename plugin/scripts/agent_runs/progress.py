"""Detect real progress: code commits and progress files that gain lines.

``progress_stamp`` returns the time of the latest progress and a fingerprint.
The fingerprint is built from high-water marks, one per source, and a mark
only ever moves forward, so a caller can compare fingerprints:

- Per repo, the newest author time of a recent commit that changes a tracked
  file outside ``.superpowers/``, ``docs/`` and files named ``progress*``.
  Author time survives amend and rebase, and checking out an older branch
  never lowers the mark. Empty and docs-only commits don't move it.
- Per progress file, the most lines it has ever had. It moves only when the
  content hash changes and the file has more lines than that. Touching it,
  rewriting it, or shrinking and regrowing it doesn't move it.

A source that errors, times out or is missing keeps its old mark, so trouble
never changes the fingerprint. Marks are kept in the state folder, and a
writer merges with what is on disk under a lock, so marks never go back.

Each repo costs one bounded ``git log`` call, within a hook call's git
budget (``gitrun``). A run lists one repo per git common dir, since that log
covers every branch, so its worktrees cost nothing more. A progress file is read only
when its modification time or size changed since the last call.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agent_runs import paths
from agent_runs.gitrun import run_git_result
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
class _FileMark:
    """A progress file's high-water mark and the cheap-skip stat."""

    mtime_ns: int
    size: int
    digest: str  # content hash at the last look
    lines: int  # the most lines the file has had
    grew: float  # modification time when it last gained lines


@dataclass
class _Marks:
    commits: dict[str, float]  # repo -> newest code commit's author time
    files: dict[str, _FileMark]


def counts_as_code(name: str) -> bool:
    """Whether a repo-relative path is code, not notes, docs or a progress file."""
    if name.startswith(EXCLUDED_DIRS):
        return False
    return not name.rsplit("/", 1)[-1].startswith("progress")


# ------------------------------------------------------------------ the marks


def _marks_file() -> Path:
    return paths.state_dir() / "progress-marks.json"


def _int(entry: dict[object, object], key: str) -> int:
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(key)
    return value


def _float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(value)
    return float(value)


def _word(entry: dict[object, object], key: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str):
        raise ValueError(key)
    return value


def _table(raw: dict[object, object], key: str) -> dict[object, object]:
    value = raw.get(key)
    if not isinstance(value, dict):
        return {}
    return cast("dict[object, object]", value)


def _parse(text: str) -> _Marks:
    marks = _Marks({}, {})
    raw: object = json.loads(text)
    if not isinstance(raw, dict):
        return marks
    data = cast("dict[object, object]", raw)
    for repo, value in _table(data, "commits").items():
        try:
            marks.commits[str(repo)] = _float(value)
        except ValueError:
            continue
    for path, value in _table(data, "files").items():
        if not isinstance(value, dict):
            continue
        entry = cast("dict[object, object]", value)
        try:
            marks.files[str(path)] = _FileMark(
                mtime_ns=_int(entry, "mtime_ns"),
                size=_int(entry, "size"),
                digest=_word(entry, "digest"),
                lines=_int(entry, "lines"),
                grew=_float(entry.get("grew")),
            )
        except ValueError:
            continue
    return marks


def _load(path: Path) -> _Marks:
    try:
        return _parse(path.read_text())
    except FileNotFoundError:
        return _Marks({}, {})
    except (OSError, ValueError) as exc:
        log_event("state-reset", what="progress-marks", error=str(exc))
        return _Marks({}, {})


def _merge(disk: _Marks, mine: _Marks) -> _Marks:
    """Keep the higher mark of each source, so a stale writer never lowers one."""
    commits = dict(disk.commits)
    for repo, when in mine.commits.items():
        commits[repo] = max(when, commits.get(repo, when))
    files = dict(disk.files)
    for name, mark in mine.files.items():
        other = files.get(name)
        if (
            other is None
            or mark.lines > other.lines
            or (mark.lines == other.lines and mark.mtime_ns >= other.mtime_ns)
        ):
            files[name] = mark
    return _Marks(commits, files)


def _save(mine: _Marks) -> None:
    """Merge with the marks on disk under a lock, then write atomically, 0644."""
    path = _marks_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_name(f"{path.name}.lock"), os.O_RDWR | os.O_CREAT, FILE_MODE)
    try:
        os.fchmod(fd, FILE_MODE)
        fcntl.flock(fd, fcntl.LOCK_EX)
        merged = _merge(_load(path), mine)
        text = json.dumps(
            {
                "commits": merged.commits,
                "files": {name: asdict(mark) for name, mark in merged.files.items()},
            },
            sort_keys=True,
        )
        handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            with os.fdopen(handle, "w") as out:
                out.write(text)
            Path(temp).chmod(FILE_MODE)
            Path(temp).replace(path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
    finally:
        os.close(fd)  # closing releases the lock


# ------------------------------------------------------------------- sources


def _newest_code_commit(repo: str, run: Run) -> float | None:
    """Newest author time of a recent code commit on HEAD; for a run with
    units also on this run's own branches (``run/<id>/*``: workers and
    integration), so a worker's commits in another worktree count. Other
    branches never count: another session's commit is not this run's
    progress. None on error or none found. Git shares a hook call's budget."""
    own = [f"--branches=run/{run.id}/*"] if run.units_repo is not None else []
    result = run_git_result(
        repo,
        "-c",
        "core.quotePath=false",
        "log",
        f"-n{RECENT_COMMITS}",
        "--format=%x00%at",
        "--name-only",
        "HEAD",
        *own,
        seconds=GIT_TIMEOUT_SECONDS,
        env={"GIT_OPTIONAL_LOCKS": "0"},
    )
    if result is None:
        log_event(
            "progress-git-error", repo=repo, error="git failed or ran out of time"
        )
        return None
    if result.returncode != 0:  # not a repo, or no commits yet
        return None
    newest: float | None = None
    for block in result.stdout.split("\0")[1:]:
        stamp, _, files = block.partition("\n")
        if not any(counts_as_code(name) for name in files.splitlines() if name):
            continue
        try:
            when = float(stamp.strip())
        except ValueError:
            continue
        newest = when if newest is None else max(newest, when)
    return newest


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


def _look(path: Path, seen: _FileMark | None) -> _FileMark | None:
    """The file's new mark, or None when it can't be read (keep the old one)."""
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
    if seen is None:
        return _FileMark(stat.st_mtime_ns, stat.st_size, digest, lines, stat.st_mtime)
    if digest != seen.digest and lines > seen.lines:
        return _FileMark(stat.st_mtime_ns, stat.st_size, digest, lines, stat.st_mtime)
    return _FileMark(stat.st_mtime_ns, stat.st_size, digest, seen.lines, seen.grew)


def progress_stamp(run: Run, repos: Sequence[str]) -> tuple[float, str]:
    """The latest progress time and a fingerprint of the run's marks.

    Returns ``(0.0, "")`` when no source has a mark yet. Never raises for git
    or file trouble; a source in trouble keeps its old mark.
    """
    marks = _load(_marks_file())
    changed = False
    parts: list[str] = []
    latest = 0.0
    for repo in dict.fromkeys(repos):
        newest = _newest_code_commit(repo, run)
        before = marks.commits.get(repo)
        if newest is not None and (before is None or newest > before):
            marks.commits[repo] = newest
            changed = True
        mark = marks.commits.get(repo)
        if mark is not None:
            latest = max(latest, mark)
            parts.append(f"commit {repo} {mark}")
    for path in dict.fromkeys(_progress_files(run, repos)):
        key = str(path)
        before_file = marks.files.get(key)
        now = _look(path, before_file)
        if now is not None and now != before_file:
            marks.files[key] = now
            changed = True
        current = marks.files.get(key)
        if current is not None:
            latest = max(latest, current.grew)
            parts.append(f"file {key} {current.lines}")
    if changed:
        try:
            _save(marks)
        except OSError as exc:
            log_event("progress-marks-error", error=str(exc))
    if not parts:
        return 0.0, ""
    fingerprint = hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()[:16]
    return latest, fingerprint
