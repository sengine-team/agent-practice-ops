"""Verification merge checks."""

from __future__ import annotations

import json
import shutil
import socket
import time
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import loads_object
from agent_ops.verification_batch import MAX_MERGES, POLICY_FILE, PROFILE, FullResult
from agent_ops.verification_scratch import (
    ScratchStorageError,
    command,
    disk_scratch_root,
    log_has_storage_failure,
    scratch_checkout,
    storage_diagnostic,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.verification_batch import Batch


_CHECK_SECONDS = 3600


def merge_limit(batch: Batch) -> int:
    pending = batch.pending()
    base = pending[0].previous if pending else batch.tip()
    code, raw = batch.run("show", f"{base}:{POLICY_FILE}")
    if code:
        raise ValueError("cannot read pinned batch policy")
    profile: object = tomllib.loads(raw).get("batch", {})
    settings = loads_object(json.dumps(profile))
    if settings is None:
        raise ValueError("invalid batch policy table")
    if settings.get("full_profile", PROFILE) != PROFILE:
        raise ValueError("unsupported batch full profile")
    cap = settings.get("max_merges", MAX_MERGES)
    if type(cap) is not int or not 1 <= cap <= MAX_MERGES:
        raise ValueError(f"batch max_merges must be an integer from 1 to {MAX_MERGES}")
    return cap


def _log_path(batch: Batch, commit: str) -> Path:
    return batch.folder / f"{commit}-{PROFILE}-{time.time_ns()}.log"


def verify(
    batch: Batch,
    commit: str,
    *,
    fresh: bool = False,
    scratch_parent: Path | None = None,
    log: Path | None = None,
) -> FullResult:
    """Run the configured initial full profile at exactly this commit."""
    existing = None if fresh else batch.result(commit)
    if existing is not None:
        return existing
    log = _log_path(batch, commit) if log is None else log
    host = socket.gethostname()
    batch.record(
        "full-started", commit=commit, profile=PROFILE, host=host, log=str(log)
    )
    members = batch.pending()
    with batch.checking():
        code, exhausted = _run_full(batch, commit, log, scratch_parent)
    if batch.pending() != members or socket.gethostname() != host:
        raise ValueError(f"Batch changed during full verification. See {log}")
    if exhausted and code is None:
        batch.record_storage("full-storage-exhausted", commit, host=host, log=str(log))
        raise ScratchStorageError(
            f"Full verification exhausted scratch storage. See {log}"
        )
    if code is None:
        raise ValueError(f"Full verification could not finish. See {log}")
    passed = code == 0
    batch.record(
        "full-result",
        commit=commit,
        profile=PROFILE,
        host=host,
        passed=passed,
        log=str(log),
        exit_code=code,
        storage_exhausted=exhausted,
    )
    return FullResult(passed, log, exhausted)


def _run_full(
    batch: Batch, commit: str, log: Path, parent: Path | None
) -> tuple[int | None, bool]:
    try:
        with scratch_checkout(batch.repo, commit, parent=parent) as scratch:
            if wait := shutil.which("wait-for-cpu"):
                code, output, _ = command([wait], scratch, _CHECK_SECONDS)
                if code != 0:
                    _ = log.write_text(output, encoding="utf-8")
                    raise ValueError(f"CPU wait failed. See {log}")
            code, output, _ = command(["just", "ci"], scratch, _CHECK_SECONDS)
            exhausted = code != 0 and storage_diagnostic(output)
            if code == 0 and not _checked_tree(batch, scratch.checkout, commit):
                code = 1
                output += (
                    "\nFull verification changed the checked commit or tracked tree.\n"
                )
            _ = log.write_text(output, encoding="utf-8")
            return code, exhausted
    except ScratchStorageError as exc:
        _ = log.write_text(f"{exc}\n", encoding="utf-8")
        return None, True


def _storage_event(batch: Batch, commit: str, kind: str) -> Mapping[str, object]:
    empty: dict[str, object] = {}
    return next(
        (
            row.fields
            for row in reversed(batch.active_events())
            if (row.kind, row.fields.get("commit"), row.fields.get("profile"))
            == (kind, commit, PROFILE)
        ),
        empty,
    )


def _primary(batch: Batch, commit: str) -> FullResult | Path:
    event = _storage_event(batch, commit, "full-storage-exhausted")
    if event.get("host") == socket.gethostname():
        return Path(str(event["log"]))
    log = _log_path(batch, commit)
    try:
        return verify(batch, commit, log=log)
    except ScratchStorageError:
        return log


def verify_pending(batch: Batch, commit: str, result: FullResult | None) -> FullResult:
    """Check a pending merge, with one disk-backed retry under the existing lease."""
    if result is not None and result.passed:
        return result
    if used := _storage_event(batch, commit, "full-storage-retry"):
        raise _storage_hold(batch, commit, str(used["detail"]))
    primary = result or _primary(batch, commit)
    if isinstance(primary, FullResult):
        if primary.passed or not _confirmed_storage(primary):
            return primary
        primary = primary.log
    if batch.tip() != commit:
        raise ValueError(
            f"Scratch storage exhausted. Original log: {primary}. "
            f"Restore the exact pending target {commit} before retrying verification."
        )
    return _retry_storage(batch, commit, primary)


def _confirmed_storage(result: FullResult) -> bool:
    if result.storage_exhausted is None:
        return log_has_storage_failure(result.log)
    return result.storage_exhausted


def _storage_hold(batch: Batch, commit: str, detail: str) -> ValueError:
    if held := _storage_event(batch, commit, "full-storage-retry-held"):
        return ValueError(str(held["detail"]))
    batch.record_storage("full-storage-retry-held", commit, detail=detail)
    return ValueError(detail)


def _retry_storage(batch: Batch, commit: str, original: Path) -> FullResult:
    parent = disk_scratch_root()
    log = _log_path(batch, commit)
    detail = f"Scratch storage exhausted. Original log: {original}. "
    if parent is None:
        detail += (
            "No writable local disk scratch root could be verified. "
            "Provide a disk-backed BUILD_SCRATCH_ROOT and have the owning lead "
            "verify the exact pending commit under the batch lease."
        )
    else:
        detail += (
            f"The one retry under {parent} did not produce a passing receipt. "
            f"Retry log: {log}. Inspect both logs and have the owning lead "
            "verify the exact pending commit under the batch lease."
        )
    batch.record_storage(
        "full-storage-retry",
        commit,
        detail=detail,
        original_log=str(original),
        retry_log=str(log),
        scratch=str(parent or ""),
        host=socket.gethostname(),
    )
    if parent is not None:
        try:
            result = verify(batch, commit, fresh=True, scratch_parent=parent, log=log)
        except (OSError, ValueError) as exc:
            detail += f" Retry stopped: {exc}"
        else:
            if result.passed:
                return result
    raise _storage_hold(batch, commit, detail)


def _checked_tree(batch: Batch, checkout: Path, commit: str) -> bool:
    prefix = ["-C", str(checkout)]
    head = batch.git([*prefix, "rev-parse", "HEAD"])
    status = batch.git([*prefix, "status", "--porcelain", "--untracked-files=no"])
    return (
        head.returncode,
        head.stdout.strip(),
        status.returncode,
        status.stdout.strip(),
    ) == (
        0,
        commit,
        0,
        "",
    )
