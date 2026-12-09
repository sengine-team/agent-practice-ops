"""Invoke ``agent-quota tmp-guard`` with safe ``rmdir`` fallback when absent."""

from __future__ import annotations

import json
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import NOT_FOUND, Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    import os
    from collections.abc import Mapping


@dataclass(frozen=True)
class TmpCleanResult:
    """Outcome of cleaning closed and orphaned pane tmpdirs."""

    removed: tuple[Path, ...] = ()
    retained: tuple[Path, ...] = ()
    errors: tuple[str, ...] = ()


def lstat_or_none(path: Path) -> os.stat_result | None:
    """Return ``path.lstat()`` or None when the path does not exist."""
    try:
        return path.lstat()
    except OSError:
        return None


def _parse_dry_run_log(stdout: str) -> set[Path] | None:
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
    try:
        parsed = (
            loads_object(Path(lines[-1]).read_text(encoding="utf-8")) if lines else None
        )
    except OSError:
        return None
    outcomes = parsed.get("outcomes") if parsed is not None else None
    if not is_list(outcomes):
        return None
    would: set[Path] = set()
    for row in outcomes:
        if isinstance(row, JsonObject) and row.get("action") in (
            "would-remove",
            "would-keep",
        ):
            raw = row.get("path")
            if isinstance(raw, str):
                would.add(Path(raw))
    return would


def _try_rmdir(path: Path, *, dry_run: bool) -> bool:
    st = lstat_or_none(path)
    if st is None:
        return True
    if not stat.S_ISDIR(st.st_mode):
        return False
    try:
        return (not any(path.iterdir())) if dry_run else (path.rmdir() is None)
    except OSError as exc:
        return isinstance(exc, FileNotFoundError)


def _rmdir_fallback(candidates: Mapping[Path, str], *, dry_run: bool) -> TmpCleanResult:
    removed = tuple(p for p in candidates if _try_rmdir(p, dry_run=dry_run))
    removed_set = set(removed)
    return TmpCleanResult(removed, tuple(p for p in candidates if p not in removed_set))


def _write_guard_list(state: Path, candidates: Mapping[Path, str]) -> Path:
    state.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(
            {
                "path": str(target),
                "owner_agent": None,
                "session": None,
                "pid": None,
                "note": note,
            },
            ensure_ascii=True,
        )
        for target, note in candidates.items()
    ]
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="ascii",
        prefix=".pane-tmp-guard-",
        suffix=".jsonl",
        dir=state,
        delete=False,
    ) as handle:
        _ = handle.write("".join(f"{line}\n" for line in lines))
        return Path(handle.name)


def _classify(
    candidates: Mapping[Path, str], stdout: str, *, dry_run: bool
) -> TmpCleanResult:
    if dry_run:
        logged = _parse_dry_run_log(stdout)
        rem = tuple(p for p in candidates if logged is None or p in logged)
    else:
        rem = tuple(p for p in candidates if lstat_or_none(p) is None)
    rem_set = set(rem)
    return TmpCleanResult(rem, tuple(p for p in candidates if p not in rem_set))


def apply_tmp_guard(
    state: Path,
    candidates: Mapping[Path, str],
    *,
    dry_run: bool,
    quota_runner: Runner | None,
) -> TmpCleanResult:
    """Apply ``agent-quota tmp-guard --mode session`` or fall back to ``rmdir``."""
    runner = quota_runner or (
        make_runner("agent-quota") if shutil.which("agent-quota") else None
    )
    if runner is None:
        return _rmdir_fallback(candidates, dry_run=dry_run)
    list_file = _write_guard_list(state, candidates)
    try:
        argv = ["tmp-guard", "apply", str(list_file), "--mode", "session"]
        res = runner([*argv, "--dry-run"] if dry_run else argv)
    finally:
        list_file.unlink(missing_ok=True)
    if res.returncode == NOT_FOUND:
        return _rmdir_fallback(candidates, dry_run=dry_run)
    if res.returncode != 0:
        detail = res.stderr.strip() or f"exit {res.returncode}"
        return TmpCleanResult(
            (), tuple(candidates), (f"agent-quota tmp-guard failed: {detail}",)
        )
    return _classify(candidates, res.stdout, dry_run=dry_run)
