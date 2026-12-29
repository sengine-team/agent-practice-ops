"""Per-pane /tmp isolation: allocation, env flags, and atomic+flock registry."""

from __future__ import annotations

import fcntl
import json
import os
import pwd
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import pane_tmp_clean as _clean
from agent_ops.jsontypes import loads_object
from agent_ops.pane_tmp_guard import TmpCleanResult as TmpCleanResult
from agent_ops.state_reads import object_to_update

if TYPE_CHECKING:
    from collections.abc import Callable

DEFAULT_TMP_ROOT = Path("/tmp/agent-ops")
TMP_ROOT_ENV = "AGENT_OPS_TMP_ROOT"
REGISTRY_NAME = "pane-tmpdirs.json"
ORPHAN_GRACE_SECONDS = _clean.ORPHAN_GRACE_SECONDS

TmpCleanOptions = _clean.TmpCleanOptions
clean_from_herdr = _clean.clean_from_herdr
clean_pane_tmpdirs = _clean.clean_pane_tmpdirs
live_pane_ids = _clean.live_pane_ids


def resolve_tmp_root(
    tmp_root: Path | None = None, *, state_dir: Path | None = None
) -> Path:
    """Use the shared tmp root only for the account's default state directory."""
    if tmp_root is not None:
        return tmp_root
    raw = os.environ.get(TMP_ROOT_ENV, "").strip()
    if raw:
        return Path(raw).expanduser()
    state = resolve_state_dir(state_dir).resolve()
    try:
        account_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return state / "pane-tmp"
    if state == (account_home / ".local/state/agent-ops").resolve():
        return DEFAULT_TMP_ROOT
    return state / "pane-tmp"


def resolve_state_dir(state_dir: Path | None = None) -> Path:
    """Return the agent-ops state directory."""
    if state_dir is not None:
        return state_dir
    override = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local/state"
    return base / "agent-ops"


def registry_path(state_dir: Path | None = None) -> Path:
    """Return the path to ``pane-tmpdirs.json``."""
    return resolve_state_dir(state_dir) / REGISTRY_NAME


def allocate(label: str = "pane", *, tmp_root: Path | None = None) -> Path:
    """Create a short mode-0700 per-pane directory. Retain label for callers."""
    root = resolve_tmp_root(tmp_root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.lstat().st_uid == os.getuid():
        root.chmod(0o700)
    slot = Path(tempfile.mkdtemp(prefix="", dir=root.resolve()))
    slot.chmod(0o700)
    return slot


def env_pairs(tmpdir: Path) -> tuple[tuple[str, str], ...]:
    """Return the three tmpdir environment variable pairs for a pane."""
    text = str(tmpdir)
    return (
        ("TMPDIR", text),
        ("AGENT_QUOTA_TMP_PARENT", text),
        ("AGENT_OPS_TMPDIR", text),
    )


def env_flags(tmpdir: Path) -> list[str]:
    """Return ``--env KEY=VAL`` flags for Herdr workspace/tab creation."""
    return [part for k, v in env_pairs(tmpdir) for part in ("--env", f"{k}={v}")]


def release_unused(tmpdir: Path) -> None:
    """Remove an empty allocated tmpdir when pane creation fails."""
    try:
        tmpdir.rmdir()
    except OSError:
        return


def read_registry(path: Path) -> dict[str, str]:
    """Read a ``pane_id -> tmpdir`` JSON object, returning empty on missing/corrupt."""
    try:
        parsed = loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    items = parsed.items() if parsed is not None else ()
    return {k: v for k, v in items if k and isinstance(v, str) and v}


def mutate_registry(
    path: Path, transform: Callable[[dict[str, str]], dict[str, str] | None]
) -> None:
    """Read, transform, and atomically rewrite ``path`` under an exclusive flock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = path.with_name(f"{path.name}.lock")
    with lock_file.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            # A spawn or cleanup continues; only the registry stays unchanged.
            if (raw := object_to_update(path)) is None:
                return
            current = {k: v for k, v in raw.items() if k and isinstance(v, str) and v}
            updated = transform(current)
            if updated is None:
                return
            payload = json.dumps(updated, indent=2, sort_keys=True) + "\n"
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                prefix=f".{path.name}.",
                dir=path.parent,
                delete=False,
            ) as staging:
                staging_path = Path(staging.name)
                _ = staging.write(payload)
            _ = staging_path.replace(path)
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def load_registry(*, state_dir: Path | None = None) -> dict[str, str]:
    """Read the ``pane_id -> tmpdir`` mapping from ``pane-tmpdirs.json``."""
    return read_registry(registry_path(state_dir))


def register(pane_id: str, tmpdir: Path, *, state_dir: Path | None = None) -> None:
    """Record ``pane_id -> tmpdir`` atomically under an advisory lock."""
    if not pane_id:
        return
    val = str(tmpdir)
    mutate_registry(registry_path(state_dir), lambda data: {**data, pane_id: val})


def finalize(pane_id: str, tmpdir: Path, *, state_dir: Path | None = None) -> None:
    """Register ``pane_id -> tmpdir``, or rmdir ``tmpdir`` if ``pane_id`` is empty."""
    if pane_id:
        register(pane_id, tmpdir, state_dir=state_dir)
    else:
        release_unused(tmpdir)


def prune_registry(reg_file: Path, drop_panes: set[str]) -> None:
    """Remove ``drop_panes`` from ``reg_file`` under flock when present."""
    if not drop_panes or not reg_file.is_file():
        return

    def _drop(current: dict[str, str]) -> dict[str, str] | None:
        updated = {k: v for k, v in current.items() if k not in drop_panes}
        return updated if len(updated) != len(current) else None

    mutate_registry(reg_file, _drop)
