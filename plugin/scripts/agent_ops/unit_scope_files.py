"""Unit scope files."""

from __future__ import annotations

import json
import os
import stat
from typing import TYPE_CHECKING

from agent_ops import paths
from agent_ops.gitrun import run_git
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.unit_rows import is_repo_file

if TYPE_CHECKING:
    from pathlib import Path


ADMISSION = "scope-admission.json"


def require(condition: object, reason: str) -> None:
    if not condition:
        raise FileScopeError(reason)


def safe_bytes(path: Path) -> bytes | None:
    try:
        info = path.lstat()
        require(
            path.resolve() == path.absolute()
            and stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o022,
            f"unsafe scope file: {path.name}",
        )
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            require(
                os.path.samestat(info, os.fstat(stream.fileno())), "scope file changed"
            )
            return stream.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FileScopeError(f"scope file unavailable: {path.name}") from exc


def record(path: Path) -> JsonObject | None:
    data = safe_bytes(path)
    if data is None:
        return None
    try:
        value: object = json.loads(data, object_pairs_hook=scope_object)
    except (ValueError, RecursionError) as exc:
        raise FileScopeError("invalid scope record") from exc
    if not isinstance(value, JsonObject):
        raise FileScopeError("expected scope record")
    return value


def check_content(repo: Path, run_id: str, unit: str, commit: str = "") -> None:
    """Verify protected bytes against the reviewed base and result."""
    row = record(paths.run_dir(run_id) / ADMISSION)
    if row is None:
        return
    review = row.get("review")
    if not isinstance(review, JsonObject) or row.get("state") != "ready":
        raise FileScopeError("missing scope review")
    configs = review.get("configs")
    if not isinstance(configs, JsonObject):
        raise FileScopeError("missing config evidence")
    for name, value in configs.items():
        if not isinstance(value, JsonObject) or value.get("unit") != unit:
            continue
        if commit:
            blob = run_git(str(repo), "rev-parse", f"{commit}:{name}")
            base = run_git(str(repo), "rev-parse", f"{commit}^1:{name}")
            parent = run_git(str(repo), "rev-parse", f"{commit}^1")
            require(base and base.strip() == value["base"], "protected base changed")
            require(
                parent and parent.strip() == review.get("base"),
                "protected base changed",
            )
        else:
            blob = run_git(str(repo), "hash-object", "--no-filters", "--", name)
        require(
            blob and blob.strip() == value["result"],
            "unreviewed protected file content",
        )


class FileScopeError(ValueError):
    """The trusted named-file scope cannot authorize this run."""


def scope_object(pairs: list[tuple[str, object]]) -> JsonObject:
    data = JsonObject(pairs)
    if len(data) != len(pairs):
        raise FileScopeError("binding contains duplicate JSON keys")
    return data


def read_file_scope(path: Path) -> JsonObject | None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FileScopeError(f"cannot inspect {path.name}: {exc}") from exc
    try:
        data: object = None
        if stat.S_ISREG(mode):
            data = json.loads(path.read_text(), object_pairs_hook=scope_object)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FileScopeError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(data, JsonObject):
        raise FileScopeError(f"{path.name} must be a regular file with a JSON object")
    return data


def unit_files(unit: str, raw: object) -> frozenset[str]:
    if not is_list(raw):
        raise FileScopeError(f"unit {unit} needs a list of repo-relative files")
    files = frozenset(p for p in raw if isinstance(p, str) and is_repo_file(p))
    if len(files) != len(raw):
        raise FileScopeError(
            f"unit {unit} has invalid or duplicate repo-relative files"
        )
    return files
