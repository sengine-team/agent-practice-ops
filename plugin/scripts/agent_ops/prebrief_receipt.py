"""Fingerprint Sprawl inputs and persist a successful full check."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.prebrief_repo import git_stdout
from agent_ops.prebrief_sources import json_object

if TYPE_CHECKING:
    from agent_ops.prebrief_repo import CommandRunner

_FINGERPRINT_COMMANDS = (
    ("rev-parse", "HEAD"),
    ("diff", "--binary", "--full-index", "--no-ext-diff", "--no-textconv", "HEAD"),
)


def _file_digest(path: Path, deadline: float) -> bytes | None:
    if path.is_symlink() or not path.is_file():
        return None
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                if time.monotonic() >= deadline:
                    return None
                digest.update(block)
    except OSError:
        return None
    return digest.digest()


def _sprawl_identity(
    root: Path, run: CommandRunner, deadline: float
) -> list[bytes] | None:
    executable = shutil.which("agent-practice-sprawl")
    if executable is None:
        return None
    tool = Path(executable).resolve()
    signature = _file_digest(tool, deadline)
    if signature is None:
        return None
    version = run((str(tool), "--version"), cwd=root, timeout=5.0)
    if version.returncode or version.timed_out:
        return None
    return [str(tool).encode(), signature, version.stdout.encode()]


def tree_fingerprint(
    root: Path, run: CommandRunner, deadline: float = math.inf
) -> str | None:
    """A hash of HEAD, the tracked diff, and untracked file contents."""
    chunks = _sprawl_identity(root, run, deadline)
    if chunks is None:
        return None
    for args in _FINGERPRINT_COMMANDS:
        text = git_stdout(root, args, run)
        if text is None:
            return None
        chunks.append(text.encode())
    others = git_stdout(root, ("ls-files", "-z", "--others", "--exclude-standard"), run)
    if others is None:
        return None
    for name in sorted(part for part in others.split("\0") if part):
        digest = _file_digest(root / name, deadline)
        if digest is None:
            return None
        chunks.append(name.encode())
        chunks.append(digest)
    return hashlib.sha256(b"\0".join(chunks)).hexdigest()


def _state_dir() -> Path:
    override = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / "agent-ops"


def _receipt_path(root: Path) -> Path:
    digest = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    return _state_dir() / "prebrief" / f"{digest}.json"


def _load_receipt(root: Path) -> dict[str, object] | None:
    try:
        raw: object = json.loads(_receipt_path(root).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return json_object(raw)


def receipt_sprawl_passes(
    root: Path, run: CommandRunner, deadline: float = math.inf
) -> bool:
    """Whether a full check recorded a Sprawl pass for this exact tree."""
    stored = _load_receipt(root)
    if stored is None or stored.get("sprawl") != "pass":
        return False
    digest = tree_fingerprint(root, run, deadline)
    return digest is not None and stored.get("fingerprint") == digest


def write_stable_receipt(
    root: Path, before: str | None, after: str | None, test_status: str
) -> None:
    """Write a receipt only when the tree still matches ``before``."""
    if before is None or before != after:
        return
    path = _receipt_path(root)
    payload = json.dumps(
        {"fingerprint": after, "sprawl": "pass", "test_audit": test_status}
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding="utf-8")
    except OSError:
        return
