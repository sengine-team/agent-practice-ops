"""Snapshot process path evidence for temporary directory cleanup."""

from __future__ import annotations

import os
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

PROC_ROOT = Path("/proc")
TMP_ENV_KEYS = (b"TMPDIR", b"AGENT_QUOTA_TMP_PARENT", b"AGENT_OPS_TMPDIR")
_NON_PANE_DAEMONS = frozenset({b"systemd", b"(sd-pam)", b"seat-agent-proxy"})


@dataclass
class ProcUse:
    """Paths processes use: cwds, open files, and tmpdir environment values."""

    paths: set[Path] = field(default_factory=set)
    argv: set[bytes] = field(default_factory=set)

    def uses(self, root: Path) -> bool:
        """Return whether any process path is ``root`` or lies under it."""
        real = Path(os.path.realpath(root))
        return any(p.is_relative_to(real) for p in self.paths) or any(
            os.fsencode(real) in arg for arg in self.argv
        )


def _readlink(path: Path, *, strict: bool) -> Path | None:
    try:
        return path.readlink()
    except OSError as exc:
        if strict and not (
            isinstance(exc, FileNotFoundError) and path.parent.name == "fd"
        ):
            raise
        return None


def _read(path: Path, *, strict: bool) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        if strict:
            raise
        return b""


def _process_paths(pid_dir: Path, use: ProcUse, *, strict: bool) -> Iterator[Path]:
    cwd = _readlink(pid_dir / "cwd", strict=strict)
    yield from filter(None, (cwd,))
    try:
        yield from filter(
            None,
            (_readlink(fd, strict=strict) for fd in (pid_dir / "fd").iterdir()),
        )
    except OSError:
        if strict:
            raise
    yield from _environment(pid_dir, cwd, strict=strict)
    if strict and cwd is not None:
        argv = (pid_dir / "cmdline").read_bytes().split(b"\0")
        use.argv.update(argv)
        yield from _strict_paths(pid_dir, cwd, argv)


def _environment(pid_dir: Path, cwd: Path | None, *, strict: bool) -> Iterator[Path]:
    keys = (*TMP_ENV_KEYS, b"TMP", b"TEMP") if strict else TMP_ENV_KEYS
    for item in _read(pid_dir / "environ", strict=strict).split(b"\0"):
        key, _, value = item.partition(b"=")
        if key in keys and value:
            path = Path(os.fsdecode(value))
            if path.is_absolute():
                yield path
            elif strict and cwd is not None:
                yield cwd / path


def _strict_paths(pid_dir: Path, cwd: Path, argv: list[bytes]) -> Iterator[Path]:
    yield (pid_dir / "root").readlink()
    yield (pid_dir / "exe").readlink()
    for arg in filter(None, argv):
        value = arg.split(b"=", 1)[-1] if arg.startswith(b"-") else arg
        yield cwd / os.fsdecode(value)
    for row in (pid_dir / "maps").read_bytes().splitlines():
        fields = row.split(maxsplit=5)
        if len(fields) == 6 and fields[5].startswith(b"/"):
            yield Path(os.fsdecode(fields[5].replace(b"\\012", b"\n")))


def _is_skippable_strict_error(pid_dir: Path, exc: OSError, use: ProcUse) -> bool:
    if isinstance(exc, (FileNotFoundError, ProcessLookupError)):
        _, _, rest = _read(pid_dir / "stat", strict=False).rpartition(b") ")
        return not pid_dir.exists() or rest.split()[:1] in ([b"Z"], [b"X"])
    if not isinstance(exc, PermissionError):
        return False
    try:
        if pid_dir.stat().st_uid != os.getuid():
            return True
    except OSError as stat_exc:
        return isinstance(stat_exc, FileNotFoundError)
    root_cwd = False
    with suppress(OSError):
        root_cwd = (pid_dir / "cwd").lstat().st_uid == 0
    comm = (
        _read(pid_dir / "comm", strict=False).strip()
        or _read(pid_dir / "stat", strict=False).partition(b"(")[2].rpartition(b")")[0]
    )
    use.argv.update(_read(pid_dir / "cmdline", strict=False).split(b"\0"))
    return root_cwd or comm in _NON_PANE_DAEMONS


def scan_processes(
    proc_root: Path = PROC_ROOT, *, strict: bool = False
) -> ProcUse | None:
    """Return None when required process evidence is unreadable."""
    try:
        pid_dirs = [d for d in proc_root.iterdir() if d.name.isdigit()]
    except OSError:
        return None
    use = ProcUse()
    for pid_dir in pid_dirs:
        try:
            paths = _process_paths(pid_dir, use, strict=strict)
            if strict:
                paths = (
                    Path(os.path.realpath(str(p).removesuffix(" (deleted)")))
                    for p in paths
                    if p.is_absolute()
                )
            use.paths.update(paths)
        except OSError as exc:
            if not _is_skippable_strict_error(pid_dir, exc, use):
                return None
    return use
