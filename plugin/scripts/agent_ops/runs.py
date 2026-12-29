"""Run records, session state, and binding a session to a run.

Everything here is stdlib-only and runs on every tool call, so each function
does a small, bounded amount of file work. State lives under the state folder
as JSON. Writers take an ``flock`` on a sibling lock file, write a temp file,
and rename it into place, so readers never see a half-written file.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import time
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agent_ops import paths
from agent_ops.declare import DEFAULT_DRAIN_GRACE_S, Run

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

VERSION = 1
ENV_RUN_ID = "AGENT_RUNS_RUN_ID"
DAMAGED = "This session's saved state at"
SESSION_ENVS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
PENDING_WINDOW_SECONDS = 120.0
LEDGER_KEEP_SECONDS = 3600.0
KEEP_SECONDS = 7 * 86400.0
MAX_CHILD_HOPS = 8
DIR_MODE = 0o755
FILE_MODE = 0o644

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass
class SessionState:
    """What the hooks remember about one session between calls."""

    run_id: str | None = None
    last_owner_prompt: float | None = None
    agents: int = 0
    agents_since_progress: int = 0
    # Finished calls per agent id ("" is the main agent), oldest agent first.
    recent_calls: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    gate_signatures: list[str] = field(default_factory=list[str])
    # Per defect ID, oldest first: [evidence, attempts, edited since the last failure].
    defects: dict[str, list[str | int | bool]] = field(
        default_factory=dict[str, list[str | int | bool]]
    )
    turns_without_tool: int = 0
    paused_reason: str | None = None
    first_seen: float | None = None
    last_progress: float | None = None
    progress_fingerprint: str = ""
    reads: dict[str, list[float]] = field(default_factory=dict[str, list[float]])
    tool_in_turn: bool = False
    system_turn: bool = False  # the turn was started by a system prompt
    last_wake: float | None = None  # the last /loop or cron wake
    # Kept by the hook (hook.py), not by the rules.
    cron_prompts: list[str] = field(default_factory=list[str])
    turn_id: str = ""
    would_logged: list[str] = field(default_factory=list[str])
    stamp_checked: float | None = None
    stamp_latest: float = 0.0
    stamp_fingerprint: str = ""
    wrap_blocks: int = 0
    pause_blocked: bool = False  # this pause already blocked one Stop
    paused_at: float | None = None  # when the current pause began
    # Plan 2b: the unit this session last held. Set, the hook never claims
    # AGENT_RUNS_UNIT on its own again, and denies work once the claim is gone.
    held_unit: str = ""
    # Paths a shell call changed outside the session's unit; the next call is
    # denied until they are restored.
    out_of_scope: list[str] = field(default_factory=list[str])
    # The last worktree denial signature logged to the run ledger as hook-deny.
    last_deny_signature: str = ""
    # The time of the last ``blocked`` ledger entry the session was told about.
    blocked_told: float = 0.0
    # The changed plan revision this session showed to the owner for approval.
    pending_plan_sha: str = ""
    # Bound execution mode (route | plan | consult | research | build | review).
    mode: str = ""
    route_stop_blocks: int = 0


# ---------------------------------------------------------------- file helpers


def _check_id(kind: str, value: str) -> str:
    if _SAFE_ID.fullmatch(value) is None:
        raise ValueError(f"unsafe {kind} id: {value!r}")
    return value


def _mkdir(path: Path) -> None:
    if path.is_dir():
        return
    _mkdir(path.parent)
    path.mkdir(mode=DIR_MODE, exist_ok=True)
    path.chmod(DIR_MODE)


def _temp_beside(path: Path) -> tuple[int, str]:
    """Open a new private file next to ``path``, as ``tempfile.mkstemp`` does.

    Every hook call writes state, and importing tempfile costs more than the
    write: it loads random, shutil and the archive codecs.
    """
    temp = str(path.with_name(f".{path.name}.{os.urandom(8).hex()}"))
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    return os.open(temp, flags, 0o600), temp


def _atomic_write(path: Path, text: str) -> None:
    _mkdir(path.parent)
    fd, temp = _temp_beside(path)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        Path(temp).chmod(FILE_MODE)
        Path(temp).replace(path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


@contextmanager
def _flock(path: Path) -> Generator[None]:
    """Hold an exclusive lock on ``<path>.lock`` for the block."""
    lock = path.with_name(f"{path.name}.lock")
    _mkdir(lock.parent)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, FILE_MODE)
    try:
        os.fchmod(fd, FILE_MODE)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing releases the lock


def atomic_write(path: Path, text: str) -> None:
    """Replace ``path`` by rename, readable by every uid that shares the tree."""
    _atomic_write(path, text)


@contextmanager
def file_lock(path: Path) -> Generator[None]:
    """Hold the exclusive ``<path>.lock`` for the block, as the run records do."""
    with _flock(path):
        yield


def _mapping(raw: object) -> dict[str, object] | None:
    if not isinstance(raw, dict):
        return None
    items = cast("dict[object, object]", raw)
    if not all(isinstance(key, str) for key in items):
        return None
    return cast("dict[str, object]", items)


def _read_saved(path: Path) -> tuple[dict[str, object] | None, bool]:
    """The saved object, and whether a file is there that could not be read."""
    try:
        raw: object = json.loads(path.read_text())
    except FileNotFoundError:
        return None, False
    except OSError:
        return None, True
    except ValueError:
        return None, False  # read, but damaged
    return _mapping(raw), False


def _read_any(path: Path) -> dict[str, object] | None:
    """The saved object at any version, or None when missing or unreadable."""
    return _read_saved(path)[0]


def read_run(run_id: str) -> tuple[Run | None, bool]:
    """One read of a run record: the run, and whether it is there but could
    not be read. Both answers come from the same read, so a passing fault
    cannot make a record look missing."""
    data, failed = _read_saved(paths.run_dir(run_id) / "run.json")
    if data is None or data.get("version") != VERSION:
        return None, failed
    try:
        return _run_from(data), False
    except ValueError:
        return None, False


def _read_json(path: Path) -> dict[str, object] | None:
    """The saved object, or None when missing, unreadable or another version."""
    data = _read_any(path)
    if data is None or data.get("version") != VERSION:
        return None
    return data


def _is_newer(data: Mapping[str, object] | None) -> bool:
    """Whether a record was written by a newer agent-ops, so is not ours to replace."""
    if data is None:
        return False
    version = data.get("version")
    return (
        isinstance(version, int) and not isinstance(version, bool) and version > VERSION
    )


def _write_json(path: Path, data: Mapping[str, object]) -> None:
    _atomic_write(path, json.dumps({"version": VERSION, **data}, sort_keys=True))


def log_event(kind: str, **fields: object) -> None:
    """Append one JSON line to ``events.jsonl``."""
    path = paths.events_file()
    _mkdir(path.parent)
    line = json.dumps({"ts": time.time(), "kind": kind, **fields}, default=str)
    with _flock(path):
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
        try:
            os.fchmod(fd, FILE_MODE)
            os.write(fd, f"{line}\n".encode())
        finally:
            os.close(fd)


# ------------------------------------------------------------ typed field reads


def _text(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(key)
    return value


def _opt_text(data: Mapping[str, object], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    return _text(data, key)


def _number(data: Mapping[str, object], key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(key)
    return float(value)


def _opt_number(data: Mapping[str, object], key: str) -> float | None:
    if data.get(key) is None:
        return None
    return _number(data, key)


def _whole(data: Mapping[str, object], key: str) -> int:
    return round(_number(data, key))


def _texts(data: Mapping[str, object], key: str) -> list[str]:
    value = data.get(key)
    if not isinstance(value, list):
        raise ValueError(key)
    items = cast("list[object]", value)
    if not all(isinstance(item, str) for item in items):
        raise ValueError(key)
    return [str(item) for item in items]


def _defects(data: Mapping[str, object]) -> dict[str, list[str | int | bool]]:
    """Defect records; missing means none, and a malformed entry is dropped."""
    table = data.get("defects")
    if not isinstance(table, dict):
        return {}
    kept: dict[str, list[str | int | bool]] = {}
    for key, value in cast("dict[object, object]", table).items():
        if not isinstance(key, str) or not isinstance(value, list):
            continue
        entry = cast("list[object]", value)
        if len(entry) != 3:
            continue
        evidence, attempts, edited = entry
        if (
            isinstance(evidence, str)
            and isinstance(attempts, int)
            and not isinstance(attempts, bool)
            and isinstance(edited, bool)
        ):
            kept[key] = [evidence, attempts, edited]
    return kept


def _opt_texts(data: Mapping[str, object], key: str) -> list[str]:
    """A list of strings; missing means empty (older records)."""
    if data.get(key) is None:
        return []
    return _texts(data, key)


def _text_map(data: Mapping[str, object], key: str) -> dict[str, str]:
    """A ``{name: str}`` field; missing means empty (older records)."""
    value = data.get(key)
    if value is None:
        return {}
    table = _mapping(value)
    if table is None or not all(isinstance(v, str) for v in table.values()):
        raise ValueError(key)
    return {k: str(v) for k, v in table.items()}


def _number_lists(data: Mapping[str, object], key: str) -> dict[str, list[float]]:
    """A ``{name: [numbers]}`` field; missing means empty (older records)."""
    value = data.get(key)
    if value is None:
        return {}
    table = _mapping(value)
    if table is None:
        raise ValueError(key)
    result: dict[str, list[float]] = {}
    for name, items in table.items():
        if not isinstance(items, list):
            raise ValueError(key)
        numbers: list[float] = []
        for item in cast("list[object]", items):
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError(key)
            numbers.append(float(item))
        result[name] = numbers
    return result


def _call_lists(data: Mapping[str, object], key: str) -> dict[str, list[str]]:
    """Call history per agent. An older record kept one list for the session."""
    value = data.get(key)
    if value is None:
        return {}
    if isinstance(value, list):
        return {"": _texts(data, key)}
    table = _mapping(value)
    if table is None:
        raise ValueError(key)
    return {name: _texts(table, name) for name in table}


def _session_from(data: Mapping[str, object]) -> SessionState:
    return SessionState(
        run_id=_opt_text(data, "run_id"),
        last_owner_prompt=_opt_number(data, "last_owner_prompt"),
        agents=_whole(data, "agents"),
        agents_since_progress=_whole(data, "agents_since_progress"),
        recent_calls=_call_lists(data, "recent_calls"),
        gate_signatures=_texts(data, "gate_signatures"),
        defects=_defects(data),
        turns_without_tool=_whole(data, "turns_without_tool"),
        paused_reason=_opt_text(data, "paused_reason"),
        first_seen=_opt_number(data, "first_seen"),
        last_progress=_opt_number(data, "last_progress"),
        progress_fingerprint=_opt_text(data, "progress_fingerprint") or "",
        reads=_number_lists(data, "reads"),
        tool_in_turn=data.get("tool_in_turn") is True,
        system_turn=data.get("system_turn") is True,
        last_wake=_opt_number(data, "last_wake"),
        cron_prompts=_opt_texts(data, "cron_prompts"),
        turn_id=_opt_text(data, "turn_id") or "",
        would_logged=_opt_texts(data, "would_logged"),
        stamp_checked=_opt_number(data, "stamp_checked"),
        stamp_latest=_opt_number(data, "stamp_latest") or 0.0,
        stamp_fingerprint=_opt_text(data, "stamp_fingerprint") or "",
        wrap_blocks=round(_opt_number(data, "wrap_blocks") or 0),
        pause_blocked=data.get("pause_blocked") is True,
        paused_at=_opt_number(data, "paused_at"),
        held_unit=_opt_text(data, "held_unit") or "",
        out_of_scope=_opt_texts(data, "out_of_scope"),
        last_deny_signature=_opt_text(data, "last_deny_signature") or "",
        blocked_told=_opt_number(data, "blocked_told") or 0.0,
        pending_plan_sha=_opt_text(data, "pending_plan_sha") or "",
        mode=_opt_text(data, "mode") or "",
        route_stop_blocks=round(_opt_number(data, "route_stop_blocks") or 0),
    )


def _drain_grace(data: Mapping[str, object]) -> float:
    grace = _opt_number(data, "drain_grace_s")
    return DEFAULT_DRAIN_GRACE_S if grace is None else grace


def _run_from(data: Mapping[str, object]) -> Run:
    return Run(
        id=_text(data, "id"),
        goal=_text(data, "goal"),
        hours=_number(data, "hours"),
        deadline=_number(data, "deadline"),
        created=_number(data, "created"),
        max_agents=_whole(data, "max_agents"),
        title=_opt_text(data, "title") or "",
        stuck_minutes=_whole(data, "stuck_minutes"),
        agents_per_item=_whole(data, "agents_per_item"),
        gate_runs_per_hour=_whole(data, "gate_runs_per_hour"),
        progress=_texts(data, "progress"),
        notify=_texts(data, "notify"),
        report=_text(data, "report"),
        status=_text(data, "status"),
        sessions=_texts(data, "sessions"),
        source=_text(data, "source"),
        repos=_texts(data, "repos"),
        units_repo=_opt_text(data, "units_repo"),
        integrator_session=_opt_text(data, "integrator_session"),
        mode_sessions=_text_map(data, "mode_sessions"),
        agents=round(_opt_number(data, "agents") or 0),
        gate_times=_number_lists(data, "gate_times"),
        wrap_started=_opt_number(data, "wrap_started"),
        marker=_opt_text(data, "marker") or "",
        draining_since=_opt_number(data, "draining_since"),
        drain_grace_s=_drain_grace(data),
        worker_kind=_opt_text(data, "worker_kind"),
        worker_model=_opt_text(data, "worker_model"),
        codex_config=_opt_texts(data, "codex_config"),
    )


# --------------------------------------------------------------- locked records


@contextmanager
def locked_run(run_id: str) -> Generator[Run | None]:
    """Lock a run record, yield it, and save it when the block ends cleanly.

    A missing, corrupt, older or newer record yields None, logs
    ``state-reset`` and writes nothing: a run is never rebuilt without its
    limits, and a newer agent-ops' record is never overwritten.
    """
    path = paths.run_dir(_check_id("run", run_id)) / "run.json"
    with ExitStack() as held:
        try:
            held.enter_context(_flock(path))
        except PermissionError:  # the run's folder cannot be read
            yield None
            return
        data = _read_any(path)
        run: Run | None = None
        if data is not None and data.get("version") == VERSION:
            try:
                run = _run_from(data)
            except ValueError:
                run = None
        if run is None:
            log_event("state-reset", what="run", id=run_id, newer=_is_newer(data))
            yield None
            return
        yield run
        _write_json(path, cast("dict[str, object]", asdict(run)))


def load_run(run_id: str) -> Run | None:
    """Read a run record without locking or repairing it, or None.

    Records are replaced by rename, so an unlocked read never sees half a
    file. A missing, unsafe, corrupt or old record gives None.
    """
    if _SAFE_ID.fullmatch(run_id) is None:
        return None
    return read_run(run_id)[0]


def all_runs() -> list[Run]:
    """Every readable run record, newest first."""
    root = paths.state_dir() / "runs"
    try:
        names = [entry.name for entry in os.scandir(root) if entry.is_dir()]
    except FileNotFoundError:
        return []
    found = [run for run in map(load_run, names) if run is not None]
    return sorted(found, key=lambda run: run.created, reverse=True)


def load_session(session_id: str) -> SessionState | None:
    """Read a session's state without locking or repairing it, or None."""
    if _SAFE_ID.fullmatch(session_id) is None:
        return None
    data = _read_json(paths.session_file(session_id))
    if data is None:
        return None
    try:
        return _session_from(data)
    except ValueError:
        return None


def session_unreadable(session_id: str) -> bool:
    """Whether a session has a state file that does not load."""
    present = paths.session_file(session_id).exists()
    return present and load_session(session_id) is None


def create_run(run: Run) -> None:
    """Save a new run record, such as a declared, adopted or headless run.

    Raises ValueError rather than overwrite a newer agent-ops' record.
    """
    path = paths.run_dir(_check_id("run", run.id)) / "run.json"
    with _flock(path):
        if _is_newer(_read_any(path)):
            raise ValueError(f"run {run.id} was saved by a newer agent-ops")
        _write_json(path, cast("dict[str, object]", asdict(run)))


def _run_listing(session_id: str) -> str | None:
    """The newest run that lists a session whose own record is damaged."""
    return next((r.id for r in all_runs() if session_id in r.sessions), None)


def _while_unreadable(path: Path, session_id: str) -> SessionState:
    """A stand-in, never saved, for a record that cannot be read just now.

    The file keeps its pause and counters. The stand-in is paused, and lets a
    Stop through, because nothing it changes is kept.
    """
    return SessionState(
        run_id=_run_listing(session_id),
        paused_reason=f"{DAMAGED} {path} cannot be read, so its pause and counters "
        "are unknown. It is left unchanged; restore read access if this lasts.",
        pause_blocked=True,
    )


def session_problem(session_id: str) -> str:
    """What to tell someone whose session record cannot be used, or ``""``."""
    if not session_unreadable(session_id):
        return ""
    path = paths.session_file(session_id)
    if _read_saved(path)[1]:
        return f"{path} cannot be read. Restore read access to it, then try again."
    if _is_newer(_read_any(path)):
        return f"{path} was saved by a newer agent-ops. Use that version."
    return (
        f"{path} is damaged, so nothing was changed. The next hook call in that "
        "session replaces it, paused, and the owner's prompt there continues it. "
        "`agent-ops resume <run id>` resumes its run."
    )


def first_notice(path: Path) -> bool:
    """True the first time this is asked for one version of a saved record."""
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        stamp = 0  # its folder cannot be read: tell once
    try:
        marker = (
            paths.state_dir() / "alerts" / f"{path.parent.name}-{path.stem}-{stamp}"
        )
        _mkdir(marker.parent)
        marker.touch(exist_ok=False)
    except FileExistsError:
        return False
    except OSError:
        return True  # better told twice than not at all
    return True


def _after_damage(
    path: Path, session_id: str, data: dict[str, object] | None
) -> SessionState:
    """The record that replaces one that cannot be used.

    A missing or older one starts from the defaults. A damaged one may have held
    a pause and a run, so it rejoins the run that lists it and starts paused.
    """
    version = None if data is None else data.get("version")
    older = isinstance(version, int) and version < VERSION
    if older or not os.path.lexists(path):
        return SessionState()
    return SessionState(
        run_id=_run_listing(session_id),
        paused_reason=f"{DAMAGED} {path} could not be read, so an earlier pause "
        "may be lost. The owner's next prompt continues this session.",
    )


@contextmanager
def locked_session(session_id: str) -> Generator[SessionState]:
    """Lock a session's state, yield it, and save it when the block ends cleanly.

    A missing or older record starts from the defaults; see ``_after_damage``
    for a corrupt one. A newer agent-ops' record is never overwritten.
    """
    path = paths.session_file(_check_id("session", session_id))
    with _flock(path):
        data, failed = _read_saved(path)
        session: SessionState | None = None
        if data is not None and data.get("version") == VERSION:
            try:
                session = _session_from(data)
            except ValueError:
                session = None
        newer = _is_newer(data)
        if failed:
            log_event("state-unreadable", what="session", id=session_id)
            session = _while_unreadable(path, session_id)
        elif session is None:
            log_event("state-reset", what="session", id=session_id, newer=newer)
            session = SessionState() if newer else _after_damage(path, session_id, data)
        yield session
        if not (newer or failed):
            _write_json(path, cast("dict[str, object]", asdict(session)))


# ---------------------------------------------------------------------- binding


def env_run_id(environ: Mapping[str, str]) -> str | None:
    """The run id the agent's environment carries, or None.

    ``agent-ops start`` prints ``export AGENT_RUNS_RUN_ID=<id>``. All three
    hosts pass the agent's environment to hooks, so this is the main binding.
    """
    value = environ.get(ENV_RUN_ID, "").strip()
    if _SAFE_ID.fullmatch(value) is None:
        return None
    return value


def reset_for_run(session: SessionState, run_id: str | None) -> None:
    """Point a session at a run and drop the state that belonged to another."""
    if session.run_id != run_id:
        session.gate_signatures = []  # failures before this run are not its streak
        session.defects = {}
    session.run_id = run_id
    session.wrap_blocks = 0
    session.held_unit = ""  # a claim belongs to one run
    session.out_of_scope = []
    session.pending_plan_sha = ""
    session.mode = ""
    session.route_stop_blocks = 0


def detach_session(session_id: str, session: SessionState, run: Run) -> None:
    """Remove a binding while the caller holds both records' locks."""
    run.sessions = [sid for sid in run.sessions if sid != session_id]
    run.mode_sessions = {
        mode: sid for mode, sid in run.mode_sessions.items() if sid != session_id
    }
    reset_for_run(session, None)
    session.paused_reason = None
    session.paused_at = None
    log_event("detach", run=run.id, session=session_id)


def bind_mode(run_id: str, session_id: str, mode: str) -> bool:
    """Bind ``session_id`` to ``mode`` in ``run_id`` and in its session state."""
    if not (paths.run_dir(_check_id("run", run_id)) / "run.json").is_file():
        return False
    with locked_run(run_id) as saved:
        if saved is None:
            return False
        saved.mode_sessions[mode] = session_id
        if session_id not in saved.sessions:
            saved.sessions.append(session_id)
    with locked_session(session_id) as state:
        state.run_id = run_id
        state.mode = mode
    log_event("mode-bound", run=run_id, session=session_id, mode=mode)
    return True


def bind_session(session_id: str, run_id: str, *, exclusive: bool = False) -> bool:
    """Attach a session to a run, in both records. Safe to repeat.

    With ``exclusive``, returns False, writing nothing, when the run already
    has a different session: the check and the bind share the run lock, so
    two racing binders cannot both win.

    Returns False, writing nothing, when the run has no record (logs
    ``unknown-run``), so a stale run id never creates a phantom run.
    """
    if not (paths.run_dir(_check_id("run", run_id)) / "run.json").is_file():
        log_event("unknown-run", session=session_id, run=run_id)
        return False
    with locked_run(run_id) as run:
        if run is None:
            return False
        if exclusive and run.sessions and session_id not in run.sessions:
            log_event("bind-lost", session=session_id, run=run_id)
            return False
        if session_id not in run.sessions:
            run.sessions.append(session_id)
    with locked_session(session_id) as session:
        if session.run_id is not None and session.run_id != run_id:
            with locked_run(session.run_id) as previous:
                if previous is not None:
                    detach_session(session_id, session, previous)
        reset_for_run(session, run_id)
    return True


def _cwd_key(cwd: str) -> str:
    return hashlib.sha1(cwd.encode(), usedforsecurity=False).hexdigest()


def _pending_file(cwd: str) -> Path:
    return paths.state_dir() / "pending" / f"{_cwd_key(cwd)}.json"


def _newcomers_file(cwd: str) -> Path:
    return paths.state_dir() / "newcomers" / f"{_cwd_key(cwd)}.json"


def bind_pending(run: Run, cwd: str, token: str, *, now: float | None = None) -> None:
    """Leave a note that the next new session in ``cwd`` may join ``run``."""
    path = _pending_file(cwd)
    with _flock(path):
        _write_json(
            path,
            {
                "run_id": run.id,
                "cwd": cwd,
                "token": token,
                "created": now or time.time(),
            },
        )


def retire_pending(run_id: str) -> None:
    """Delete every pending note for ``run_id``, once a session has bound to
    the run through its own start output, so no other session can join it."""
    folder = _pending_file("").parent
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        with _flock(path):
            data = _read_json(path)
            if data is not None and _opt_text(data, "run_id") == run_id:
                path.unlink(missing_ok=True)


def _first_seen(cwd: str, session_id: str, now: float) -> dict[str, float]:
    """Record a new session in the cwd's ledger and return the ledger."""
    path = _newcomers_file(cwd)
    with _flock(path):
        data = _read_json(path) or {}
        seen: dict[str, float] = {}
        for key, value in data.items():
            if key != "version" and isinstance(value, (int, float)):
                seen[key] = float(value)
        seen = {k: v for k, v in seen.items() if now - v < LEDGER_KEEP_SECONDS}
        if session_id not in seen:
            seen[session_id] = now
            _write_json(path, dict(seen))
        return seen


def note_new_session(session_id: str, cwd: str, now: float) -> None:
    """Record that a session first appeared in ``cwd``.

    Call from a session-start hook, so two sessions that open close together
    are both known before either one makes its first claim.
    """
    _first_seen(cwd, session_id, now)


def claim_pending(session_id: str, cwd: str, now: float) -> str | None:
    """Bind a brand-new session to a pending run in the same cwd.

    Binds only when the session has no state yet (call this before creating
    it), the cwd matches exactly, the call is within 120 s of the pending note,
    and no other new session in that cwd appeared within 120 s of the note.
    Two such sessions tie: neither binds, and ``ambiguous-bind`` is logged.
    """
    if paths.session_file(_check_id("session", session_id)).exists():
        return None
    if _child_file(session_id).exists():
        return None
    seen = _first_seen(cwd, session_id, now)
    path = _pending_file(cwd)
    with _flock(path):
        data = _read_json(path)
        if data is None:
            return None
        run_id = _text(data, "run_id")
        created = _number(data, "created")
        if now - created > PENDING_WINDOW_SECONDS:
            return None
        claimed = load_run(run_id)
        if claimed is None or claimed.sessions:
            return None  # a run that already has a session is not up for claim
        rivals = [
            other
            for other, first in seen.items()
            if other != session_id
            and abs(first - created) <= PENDING_WINDOW_SECONDS
            and not _child_file(other).exists()
        ]
        if rivals:
            log_event(
                "ambiguous-bind", session=session_id, cwd=cwd, run=run_id, rivals=rivals
            )
            return None
        path.unlink(missing_ok=True)
    if not bind_session(session_id, run_id, exclusive=True):
        return None
    return run_id


# ---------------------------------------------------------------------- markers


def _markers_file() -> Path:
    return paths.state_dir() / "markers.json"


def _read_markers() -> dict[str, object] | None:
    """The marker table, empty if never written, or None when it cannot be used.

    A table that cannot be read says nothing about which markers are spent, so
    it is neither trusted nor replaced.
    """
    path = _markers_file()
    data = _read_any(path)
    if _is_newer(data) or (data is None and os.path.lexists(path)):
        log_event("state-unreadable", what="markers", path=str(path))
        return None
    return data if data is not None and data.get("version") == VERSION else {}


def remember_marker(key: str, run_id: str) -> None:
    """Note that the marker ``key`` (a Codex goal, an overnight contract or a
    coordinator status file) was adopted as ``run_id``."""
    if not key:
        return
    path = _markers_file()
    with _flock(path):
        if (data := _read_markers()) is None:
            return
        kept = {k: v for k, v in data.items() if k != "version"}
        kept[key] = run_id
        _write_json(path, _pruned(kept))


def _stale_coordinator(key: str, run_id: object) -> bool:
    """A ``coord:`` key whose run file has sat untouched for 7 days.

    A run that never ended counts as unspent already, so its key goes. An
    ended run's key stays while its session's own file exists, because that
    session may still be working detached and must not rejoin.
    """
    if not key.startswith("coord:") or not isinstance(run_id, str):
        return False
    run = load_run(run_id)
    if run is None:
        return False
    try:
        modified = (paths.run_dir(run_id) / "run.json").stat().st_mtime
    except OSError:
        return False
    if time.time() - modified <= KEEP_SECONDS:
        return False
    if run.status != "ended":
        return True
    return not paths.session_file(key.rpartition(":")[2]).exists()


def _pruned(data: Mapping[str, object]) -> dict[str, object]:
    return {k: v for k, v in data.items() if not _stale_coordinator(k, v)}


def marker_spent(key: str) -> bool:
    """Whether a marker was adopted before by a run that has ended or is gone.

    Such a marker is never adopted again, so a session detached from an
    ended run does not join a fresh copy of it on its next call. While the
    marker table cannot be read, every marker counts as spent.
    """
    if (data := _read_markers()) is None:
        return True
    run_id = data.get(key)
    if not isinstance(run_id, str):
        return False
    run = load_run(run_id)
    return run is None or run.status == "ended"


# -------------------------------------------------------------------- subagents


def _child_file(session_id: str) -> Path:
    return paths.state_dir() / "children" / f"{_check_id('session', session_id)}.json"


def record_child(child_session_id: str, parent_session_id: str) -> None:
    """Remember that a subagent's own session id belongs to its parent (Grok)."""
    _check_id("session", parent_session_id)
    _write_json(_child_file(child_session_id), {"parent": parent_session_id})


def resolve_session(session_id: str) -> str:
    """The top-level session an id counts against.

    On Claude and Codex a subagent's events already carry the parent's id, so
    this returns the id unchanged.
    """
    current = session_id
    for _ in range(MAX_CHILD_HOPS):
        data = _read_json(_child_file(current))
        if data is None:
            break
        current = _text(data, "parent")
    return current


def calling_sessions(environ: Mapping[str, str]) -> list[str]:
    """The calling session's id, as each host's shell variable gives it."""
    found: list[str] = []
    for key in SESSION_ENVS:
        session_id = environ.get(key, "").strip()
        if not session_id:
            continue
        try:
            found.append(resolve_session(session_id))
        except ValueError:
            continue  # not a safe session id, so not one of ours
    return found
