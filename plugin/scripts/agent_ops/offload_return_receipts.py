"""Copy verification receipts for a returned offload tip over ``peer-ssh``."""

from __future__ import annotations

import base64
import shlex
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.commands import git_common_dir
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.offload_return import RemoteDispatch

_STORE = ("agent-practice", "receipts")
_DUMP_RECEIPTS = (
    "import base64,json,os,sys\nfrom pathlib import Path\n"
    "x=os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state')\n"
    f"d=Path(x,*{_STORE!r},sys.argv[1],sys.argv[2])\n"
    "out={}\n"
    "for p in sorted(d.rglob('*')) if d.is_dir() else ():\n"
    " if p.is_file() and not p.is_symlink():\n"
    "  out[p.relative_to(d).as_posix()]=base64.b64encode(p.read_bytes()).decode('ascii')\n"
    "print(json.dumps(out))\n"
)


def _safe_parts(rel: str) -> tuple[str, ...] | None:
    if not rel or "\x00" in rel:
        return None
    path = PurePosixPath(rel)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        return None
    return path.parts


def _replace_receipts(stage: Path, dest: Path) -> None:
    backup = dest.with_name(f".{dest.name}.previous")
    with divisions.file_lock(dest):
        if backup.exists():
            if dest.exists():
                shutil.rmtree(backup)
            else:
                _ = backup.rename(dest)
        if dest.exists():
            _ = dest.rename(backup)
        try:
            _ = stage.rename(dest)
        except OSError:
            if backup.exists():
                _ = backup.rename(dest)
            raise
        if backup.exists():
            shutil.rmtree(backup)


def _write_files(dest: Path, files: JsonObject) -> str:
    stage: Path | None = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=f".{dest.name}-", dir=dest.parent))
        for rel, encoded in files.items():
            parts = _safe_parts(rel)
            if parts is None or not isinstance(encoded, str):
                return f"unsafe receipt path {rel!r}"
            try:
                raw = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                return f"invalid receipt data for {rel!r}: {exc}"
            target = stage.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            _ = target.write_bytes(raw)
        _replace_receipts(stage, dest)
    except OSError as exc:
        return str(exc)
    finally:
        if stage is not None and stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
    return ""


def copy_receipts(rec: RemoteDispatch, tip: str, git: Runner, ssh: Runner) -> str:
    """Copy ``receipts/<repo>/<tip>`` from ``rec.ssh_host`` into local XDG state."""
    from agent_ops import merge_holds

    merge_holds.require_pickup(rec.dispatch_id)
    repo = Path(rec.repo)
    common = git_common_dir(repo, git)
    name = common.parent.name if common is not None else repo.name
    cmd = f"python3 -c {shlex.quote(_DUMP_RECEIPTS)} {shlex.quote(name)} {shlex.quote(tip)}"
    done = ssh((rec.ssh_host, cmd))
    if done.returncode != 0:
        lines = done.stderr.strip().splitlines()
        why = lines[-1] if lines else "ssh failed"
        return f"Could not copy receipts for dispatch/{rec.dispatch_id} from {rec.host}: {why}"
    files = loads_object(done.stdout)
    if files is None:
        return f"Could not copy receipts for dispatch/{rec.dispatch_id} from {rec.host}: unreadable receipt list"
    if not files:
        return ""
    state_root = divisions.xdg_path("XDG_STATE_HOME", (".local", "state")).parent
    problem = _write_files(state_root.joinpath(*_STORE, name, tip), files)
    return (
        f"Could not copy receipts for dispatch/{rec.dispatch_id} from {rec.host}: {problem}"
        if problem
        else ""
    )
