"""Claims with leases on a parallel run's units, and the scope they grant.

A claim is the file ``<git common dir>/agent-ops/<run_id>/claims/<unit>.json``
holding ``holder`` (the session id), ``worktree``, ``branch``, ``base`` (the
commit the worker branch started from), ``renewed`` and ``ttl_s`` (1200). It
is created with ``O_CREAT|O_EXCL``. The holder's hook calls renew it at most
once a minute, and it expires when ``now > renewed + ttl_s``.

Every change to the claims happens under one run-wide ``flock`` on
``claims.lock`` in the same folder, so the worker cap and the claim are
checked together. Taking over an expired claim renames the old file to a
unique name first (only one rename wins), creates the new file with
``O_EXCL``, and logs ``takeover`` in the ledger. Locks are taken session,
then run, then claims, then ``units.json``.

``units.json`` follows the claims: a claim sets the unit's status to
``claimed`` and a release sets it back to ``todo``, unless it is ``done`` or
``blocked``. A live claim file wins over whatever ``units.json`` says.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from agent_ops import ledger, paths, units
from agent_ops.config_guard import config_guard_for as config_guard_for
from agent_ops.gitrun import run_git
from agent_ops.integration import integration_branch, merged_units, unit_worktree
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.modules import TESTS_MODULE, UNASSIGNED, is_test_for
from agent_ops.runs import DIR_MODE, FILE_MODE, atomic_write, file_lock, log_event
from agent_ops.tiers import DEFAULT_MODE, Mode, is_read_only_mode
from agent_ops.unit_rows import is_repo_file

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.modules import ModuleMap
    from agent_ops.units import Approval, PlanState, Unit, Units

CLAIMS = "claims"
TTL_S = 1200
RENEW_SECONDS = 60.0
MAX_WORKERS = 4

type Refusal = Literal[
    "taken",
    "deps",
    "skeleton",
    "workers",
    "unapproved",
    "unknown",
    "done",
    "blocked",
    "worktree",
    "main-checkout",
]

EXPLAIN: Mapping[Refusal, str] = {
    "taken": "another session holds it",
    "deps": (
        "a unit it depends on is not merged into the integration branch yet "
        "(`agent-ops integrate` merges done units)"
    ),
    "skeleton": (
        "the walking skeleton is not merged into the integration branch yet "
        "(`agent-ops integrate` merges it), or the owner has not replied since"
    ),
    "workers": f"{MAX_WORKERS} units are claimed already, the most a run allows",
    "unapproved": "the plan is not approved, or units.json changed since",
    "unknown": "the plan has no such unit",
    "done": "it is done",
    "blocked": (
        "the integrator marked it blocked; once its branch is fixed, "
        "`agent-ops units unblock <unit>` puts it back"
    ),
    "worktree": "this worktree already holds a claim on another unit",
    "main-checkout": (
        "this is the repo's main checkout; a worker claims from its own unit "
        "worktree (`agent-ops spawn <unit>` makes one)"
    ),
}


@dataclass(frozen=True)
class Claim:
    """One unit's lease, as stored in its claim file."""

    unit: str
    holder: str
    worktree: str
    branch: str
    base: str
    renewed: float
    ttl_s: int = TTL_S


def expired(claim: Claim, now: float) -> bool:
    return now > claim.renewed + claim.ttl_s


def renew_due(claim: Claim, now: float) -> bool:
    """Whether a holder's call should renew the claim: at most once a minute."""
    return now - claim.renewed >= RENEW_SECONDS


# ------------------------------------------------------------------ files


def claims_dir(folder: Path) -> Path:
    """The claim files of the run whose units folder is ``folder``."""
    return folder / CLAIMS


def _claim_file(folder: Path, unit: str) -> Path:
    if units.UNIT_ID.fullmatch(unit) is None:
        raise ValueError(f"unit id {unit!r} must match {units.UNIT_ID_RULE}")
    return claims_dir(folder) / f"{unit}.json"


def _from(data: Mapping[str, object]) -> Claim | None:
    texts = [data.get(key) for key in ("unit", "holder", "worktree", "branch", "base")]
    renewed, ttl = data.get("renewed"), data.get("ttl_s")
    if not all(isinstance(text, str) for text in texts):
        return None
    if isinstance(renewed, bool) or not isinstance(renewed, (int, float)):
        return None
    if isinstance(ttl, bool) or not isinstance(ttl, int):
        return None
    unit, holder, worktree, branch, base = (str(text) for text in texts)
    return Claim(unit, holder, worktree, branch, base, float(renewed), ttl)


def _read(path: Path) -> Claim | None:
    """The claim in ``path``; None when there is no file.

    A file being created, or one that is unreadable, counts as a claim by an
    unknown holder renewed at the file's mtime, so it is never taken over
    early.
    """
    try:
        text = path.read_text()
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return None
    data = loads_object(text)
    found = _from(data) if data is not None else None
    if found is None:
        return Claim(path.stem, "", "", "", "", mtime)
    return found


def _all(folder: Path) -> list[Claim]:
    try:
        names = sorted(entry.name for entry in os.scandir(claims_dir(folder)))
    except FileNotFoundError:
        return []
    found = [
        _read(claims_dir(folder) / name) for name in names if name.endswith(".json")
    ]
    return [claim for claim in found if claim is not None]


def _create(path: Path, claim: Claim) -> bool:
    """Write a new claim file; False when one already exists."""
    if not path.parent.is_dir():
        path.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        path.parent.chmod(DIR_MODE)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    except FileExistsError:
        return False
    try:
        os.fchmod(fd, FILE_MODE)
        _ = os.write(fd, json.dumps(asdict(claim), indent=1).encode())
    finally:
        os.close(fd)
    return True


def _save(path: Path, claim: Claim) -> None:
    atomic_write(path, json.dumps(asdict(claim), indent=1))


# ---------------------------------------------------------------- reading


def held_by(repo: Path, run_id: str, holder: str) -> Claim | None:
    """The claim a session holds, expired or not, until another takes it."""
    folder = units.units_dir(repo, run_id)
    if folder is None or not holder:
        return None
    return next((c for c in _all(folder) if c.holder == holder), None)


def _recorded_claims(repo: Path, run_id: str) -> list[Claim]:
    """Every current claim file for the run, including expired leases."""
    folder = units.units_dir(repo, run_id)
    return _all(folder) if folder is not None else []


def live_claims(repo: Path, run_id: str, now: float) -> list[Claim]:
    """Every unexpired claim of the run."""
    return [c for c in _recorded_claims(repo, run_id) if not expired(c, now)]


def holder_of(repo: Path, run_id: str, unit: str) -> str:
    """The session in a unit's claim file, expired or not; empty when none."""
    folder = units.units_dir(repo, run_id)
    if folder is None or units.UNIT_ID.fullmatch(unit) is None:
        return ""
    found = _read(_claim_file(folder, unit))
    return found.holder if found is not None else ""


def live_units(repo: Path, run_id: str, now: float) -> frozenset[str]:
    """The units with an unexpired claim."""
    return frozenset(c.unit for c in live_claims(repo, run_id, now))


def _matches_session(claim: Claim, agent: JsonObject) -> bool:
    session = agent.get("agent_session")
    return (
        bool(claim.holder)
        and isinstance(session, JsonObject)
        and claim.holder == session.get("value")
    )


def _matches_holder(claim: Claim, agent: JsonObject) -> bool:
    return _matches_session(claim, agent) or (
        bool(claim.worktree)
        and claim.worktree in (agent.get("cwd"), agent.get("foreground_cwd"))
    )


_INACTIVE = ("idle", "done", "exited", "stopped")


def _herdr_agents(herdr: Runner) -> list[JsonObject] | None:
    result = herdr(["agent", "list"])
    payload = loads_object(result.stdout) if result.returncode == 0 else None
    envelope = payload.get("result") if payload is not None else None
    rows = envelope.get("agents") if isinstance(envelope, JsonObject) else None
    if not is_list(rows):
        return None
    agents = [row for row in rows if isinstance(row, JsonObject)]
    return agents if len(agents) == len(rows) else None


@dataclass(frozen=True)
class TickClaims:
    """One tick's claim reconciliation inputs."""

    repo: Path
    run_id: str
    now: float
    recoverable: Collection[str]
    dry_run: bool


def _release_inactive(req: TickClaims, claim: Claim) -> bool:
    if req.dry_run:
        return True
    with _held_claim(req.repo, req.run_id, claim.unit, claim.holder) as held:
        if held is None or held.claim != claim:
            return False
        _drop_claim(req.repo, req.run_id, held, req.now)
    return True


def _protect_claim(
    req: TickClaims, claim: Claim, agents: Sequence[JsonObject] | None
) -> bool:
    if agents is None:
        return True
    matched = [agent for agent in agents if _matches_holder(claim, agent)]
    if any(agent.get("agent_status") not in _INACTIVE for agent in matched):
        return True
    dedicated = claim.worktree == str(unit_worktree(req.repo, req.run_id, claim.unit))
    if matched and (dedicated or any(_matches_session(claim, row) for row in matched)):
        return not _release_inactive(req, claim)
    return not expired(claim, req.now)


def tick_claim_units(req: TickClaims, herdr: Runner) -> set[str]:
    """Release confirmed inactive holders and protect leases during inventory outages."""
    recorded = _recorded_claims(req.repo, req.run_id)
    candidates = [c for c in recorded if c.unit in req.recoverable]
    agents = _herdr_agents(herdr) if candidates else None
    return {c.unit for c in candidates if _protect_claim(req, c, agents)} | {
        c.unit
        for c in recorded
        if c.unit not in req.recoverable and not expired(c, req.now)
    }


def effective_units(found: Units, live: Collection[str]) -> Units:
    """``units.json`` with each status as the claim files say: a live claim
    means ``claimed``, and ``claimed`` without one means ``todo``."""
    rows: list[Unit] = []
    for unit in found.units:
        if unit.id in live and unit.status == "todo":
            rows.append(replace(unit, status="claimed"))
        elif unit.id not in live and unit.status == "claimed":
            rows.append(replace(unit, status="todo"))
        else:
            rows.append(unit)
    return replace(found, units=rows)


def _main_checkout(repo: Path, worktree: str) -> bool:
    """Whether ``worktree`` is the repo's main checkout: the units repo, or
    the folder that holds the git common dir (``<main>/.git``)."""
    mains = {repo.resolve(), units.main_checkout(repo).resolve()}
    return Path(worktree).resolve() in mains


def _open(state: PlanState) -> bool:
    return not state.held and state.approval is not None and state.units is not None


def _merged(repo: Path, run_id: str, merged: Collection[str] | None) -> frozenset[str]:
    """The given merged units, or ``merged_units`` when none were given.

    The hook passes them, gathered before its locks, so no git runs under a
    lock; any other caller lets this run git.
    """
    return frozenset(merged) if merged is not None else merged_units(repo, run_id)


def next_claimable(
    repo: Path,
    run_id: str,
    now: float,
    *,
    worktree: str | None = None,
    merged: Collection[str] | None = None,
) -> list[str]:
    """Units with room for a new claim, restricted to the worktree if given."""
    finished = _merged(repo, run_id, merged)
    state = units.plan_state(repo, run_id)
    if not _open(state) or state.units is None:
        return []
    live = live_claims(repo, run_id, now)
    effective = effective_units(state.units, {c.unit for c in live})
    ready = set(units.claimable(effective, now, state.approval, finished, state.done))
    writable = not _writable_cap_full(effective, live, MAX_WORKERS, finished)
    assigned = _assigned_unit(repo, run_id, effective, worktree)
    if worktree is not None:
        writable = (
            writable
            and not _main_checkout(repo, worktree)
            and all(c.worktree != worktree for c in live)
        )
    return [
        u.id
        for u in effective.units
        if u.id in ready
        and u.id not in finished
        and assigned in (None, u.id)
        and (writable or is_read_only_mode(u.mode))
    ]


def _assigned_unit(
    repo: Path, run_id: str, plan: Units, worktree: str | None
) -> str | None:
    if worktree is None:
        return None
    tree = Path(worktree)
    return next(
        (u.id for u in plan.units if unit_worktree(repo, run_id, u.id) == tree), None
    )


def _writable_cap_full(
    plan_units: Units | None,
    live: Sequence[Claim],
    max_workers: int,
    merged: Collection[str] = (),
) -> bool:
    pol = plan_units.run_policy if plan_units else None
    cap = (
        pol.max_workers
        if pol and pol.max_workers and max_workers == MAX_WORKERS
        else max_workers
    )
    modes: dict[str, Mode] = {
        u.id: u.mode for u in (plan_units.units if plan_units else ())
    }
    n = sum(
        c.unit not in merged and not is_read_only_mode(modes.get(c.unit, DEFAULT_MODE))
        for c in live
    )
    return n >= cap


def why_not(
    repo: Path,
    run_id: str,
    unit: str,
    now: float,
    *,
    max_workers: int = MAX_WORKERS,
    merged: Collection[str] | None = None,
) -> Refusal | None:
    """Why no new session could claim ``unit`` now, or None when one could.

    It changes nothing; ``spawn`` asks it before it makes a worktree. The
    checks are the ones ``claim`` makes, minus the worktree the claimant is in.
    """
    finished = _merged(repo, run_id, merged)
    state = units.plan_state(repo, run_id)
    if not _open(state) or state.units is None:
        return "unapproved"
    target = next((u for u in state.units.units if u.id == unit), None)
    if target is None:
        return "unknown"
    live = live_claims(repo, run_id, now)
    if any(c.unit == unit for c in live):
        return "taken"
    refused = _gate(state, target, now, finished)
    if refused is not None:
        return refused
    if is_read_only_mode(target.mode):
        return None
    return (
        "workers"
        if _writable_cap_full(state.units, live, max_workers, finished)
        else None
    )


def _gate(
    state: PlanState, unit: Unit, now: float, merged: Collection[str]
) -> Refusal | None:
    """Why a unit with no live claim cannot be claimed, if it cannot.

    What it builds on must be merged, not merely done (see
    ``units.claimable``).
    """
    if state.units is None or state.approval is None:
        return "unapproved"
    if unit.status == "done":
        return "done"
    if unit.status == "blocked":
        return "blocked"
    finished = units.satisfied_deps(state.units, merged, state.done)
    if not all(need in finished for need in unit.depends_on):
        return "deps"
    if not unit.skeleton and not units.skeleton_open(
        state.units, now, state.approval, finished
    ):
        return "skeleton"
    return None


# ------------------------------------------------------------------ changes


def claim(
    repo: Path,
    run_id: str,
    unit: str,
    holder: str,
    worktree: str,
    branch: str,
    now: float,
    *,
    base: str,
    max_workers: int = MAX_WORKERS,
    merged: Collection[str] | None = None,
) -> Claim | Refusal:
    """Claim a unit for a session; the claim, or why it was refused.

    The holder of a live claim may claim it again, which renews it.
    ``merged`` is ``integration.merged_units``, read before the lock.
    """
    folder = units.units_dir(repo, run_id)
    if folder is None:
        return "unapproved"
    finished = _merged(repo, run_id, merged)
    path = _claim_file(folder, unit)
    with file_lock(claims_dir(folder)):
        state = units.plan_state(repo, run_id)
        target = _target(state, repo, unit, worktree)
        if isinstance(target, str):
            return target
        if unit in finished:
            return "done"
        current = _read(path)
        if current is not None and not expired(current, now):
            return _claim_again(path, current, holder, now)
        refused = _gate(state, target, now, finished)
        if refused is not None:
            return refused
        if not is_read_only_mode(target.mode):
            others = [c for c in _all(folder) if c.unit != unit and not expired(c, now)]
            refused = _no_room(others, worktree, max_workers, state.units, finished)
            if refused is not None:
                return refused
        made = Claim(unit, holder, worktree, branch, base, now)
        if not _replace_expired(path, current, made):
            return "taken"
        _record_claim(folder, made, current, now)
        _ = units.set_status(repo, run_id, unit, "claimed")
    log_event("claim", run=run_id, unit=unit, session=holder, takeover=bool(current))
    return made


def _target(state: PlanState, repo: Path, unit: str, worktree: str) -> Unit | Refusal:
    """The unit to claim, or why the plan or the worktree refuses it."""
    if not _open(state) or state.units is None:
        return "unapproved"
    target = next((u for u in state.units.units if u.id == unit), None)
    if target is None:
        return "unknown"
    if not is_read_only_mode(target.mode) and _main_checkout(repo, worktree):
        return "main-checkout"
    return target


def _claim_again(
    path: Path, current: Claim, holder: str, now: float
) -> Claim | Refusal:
    """A live claim: renewed for its holder, taken for anyone else."""
    if current.holder != holder:
        return "taken"
    renewed = replace(current, renewed=now)
    _save(path, renewed)
    return renewed


def _no_room(
    others: Sequence[Claim],
    worktree: str,
    max_workers: int,
    plan_units: Units | None,
    merged: Collection[str],
) -> Refusal | None:
    """Why other live claims leave no room for a writable claim, if they do."""
    if any(c.worktree == worktree for c in others):
        return "worktree"
    return (
        "workers"
        if _writable_cap_full(plan_units, others, max_workers, merged)
        else None
    )


def _replace_expired(path: Path, current: Claim | None, made: Claim) -> bool:
    """Set an expired claim file aside and create the new one; False when
    another taker won either race."""
    if current is not None:
        aside = path.with_name(f"{path.name}.expired-{secrets.token_hex(6)}")
        try:
            path.rename(aside)  # only one rename of the expired file wins
        except FileNotFoundError:
            return False
        aside.unlink(missing_ok=True)
    return _create(path, made)


def _record_claim(folder: Path, made: Claim, current: Claim | None, now: float) -> None:
    """Write the takeover, if any, and the claim to the ledger."""
    if current is not None:
        ledger.append(
            folder,
            "takeover",
            now,
            unit=made.unit,
            holder=made.holder,
            previous=current.holder,
            previous_renewed=current.renewed,
        )
    ledger.append(
        folder,
        "claim",
        now,
        unit=made.unit,
        holder=made.holder,
        worktree=made.worktree,
        branch=made.branch,
        base=made.base,
    )


@dataclass(frozen=True)
class _Held:
    """A claim its holder still owns, with where it lives."""

    folder: Path
    path: Path
    claim: Claim


@contextmanager
def _held_claim(
    repo: Path, run_id: str, unit: str, holder: str
) -> Generator[_Held | None]:
    """Hold the claims lock; yield the holder's claim on ``unit``, or None."""
    folder = units.units_dir(repo, run_id)
    if folder is None:
        yield None
        return
    path = _claim_file(folder, unit)
    with file_lock(claims_dir(folder)):
        current = _read(path)
        if current is None or current.holder != holder:
            yield None
        else:
            yield _Held(folder, path, current)


def renew(
    repo: Path,
    run_id: str,
    unit: str,
    holder: str,
    now: float,
    *,
    max_workers: int = MAX_WORKERS,
    merged: Collection[str] | None = None,
) -> bool:
    """Renew a claim still held by its worker on an unmerged unit.

    An expired claim nobody took over is revived only while the worker cap
    has room. Read merged units before taking the claims lock.
    """
    finished = _merged(repo, run_id, merged)
    with _held_claim(repo, run_id, unit, holder) as held:
        if held is None or unit in finished:
            return False
        if expired(held.claim, now):
            found = units.load_units(repo, run_id)
            row = (
                next((u for u in found.units if u.id == unit), None) if found else None
            )
            others = [
                c for c in _all(held.folder) if c.unit != unit and not expired(c, now)
            ]
            if (row is None or not is_read_only_mode(row.mode)) and _writable_cap_full(
                found, others, max_workers, finished
            ):
                return False
        _save(held.path, replace(held.claim, renewed=now))
    return True


def _drop_claim(repo: Path, run_id: str, held: _Held, now: float) -> None:
    """Remove a claim while holding the claims lock."""
    unit, holder = held.claim.unit, held.claim.holder
    held.path.unlink()
    _ = units.set_status(repo, run_id, unit, "todo", only_from="claimed")
    ledger.append(held.folder, "release", now, unit=unit, holder=holder)
    log_event("release", run=run_id, unit=unit, session=holder)


def release(repo: Path, run_id: str, unit: str, holder: str, now: float) -> bool:
    """Give up the holder's claim on ``unit``; False when it holds none."""
    with _held_claim(repo, run_id, unit, holder) as held:
        if held is None:
            return False
        _drop_claim(repo, run_id, held, now)
    return True


def refusal_text(run_id: str, unit: str, refused: Refusal) -> str:
    """What a worker is told when its claim is refused."""
    return f"Run {run_id}: unit {unit} cannot be claimed: {EXPLAIN[refused]}. Tell the owner and stop."


# -------------------------------------------------------------------- scope


NOTES = ".superpowers/"  # notes a worker may keep in any unit
UNIT_FILE_SCOPE = "unit-file-scope.json"


class FileScopeError(ValueError):
    """The trusted named-file scope cannot authorize this run."""


def _scope_object(pairs: list[tuple[str, object]]) -> JsonObject:
    data = JsonObject(pairs)
    if len(data) != len(pairs):
        raise FileScopeError("binding contains duplicate JSON keys")
    return data


def _read_file_scope(path: Path) -> JsonObject | None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FileScopeError(f"cannot inspect {path.name}: {exc}") from exc
    try:
        data: object = (
            json.loads(path.read_text(), object_pairs_hook=_scope_object)
            if stat.S_ISREG(mode)
            else None
        )
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FileScopeError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(data, JsonObject):
        raise FileScopeError(f"{path.name} must be a regular file with a JSON object")
    return data


def _unit_files(unit: str, raw: object) -> frozenset[str]:
    if not is_list(raw):
        raise FileScopeError(f"unit {unit} needs a list of repo-relative files")
    files = frozenset(p for p in raw if isinstance(p, str) and is_repo_file(p))
    if len(files) != len(raw):
        raise FileScopeError(
            f"unit {unit} has invalid or duplicate repo-relative files"
        )
    return files


def file_scopes(
    repo: Path, run_id: str, approval: Approval
) -> dict[str, frozenset[str]] | None:
    """Load a reviewed binding from the protected run state.

    The JSON object contains ``repo`` (resolved checkout), ``run``, ``plan_sha``
    (original approval SHA), and ``units`` (each approved unit ID to exact paths).
    A run with no binding uses its approved module scope.
    """
    data = _read_file_scope(paths.run_dir(run_id) / UNIT_FILE_SCOPE)
    if data is None:
        return None
    if data.keys() != {"repo", "run", "plan_sha", "units"}:
        raise FileScopeError("binding requires exactly repo, run, plan_sha and units")
    identity = (data.get("repo"), data.get("run"), data.get("plan_sha"))
    if identity != (str(repo.resolve()), run_id, approval.plan_sha):
        raise FileScopeError(
            "binding does not match the approved repo, run and plan SHA"
        )
    rows = data.get("units")
    if not isinstance(rows, JsonObject) or rows.keys() != {
        unit.id for unit in approval.units.units
    }:
        raise FileScopeError("binding must name every approved unit exactly once")
    return {ident: _unit_files(ident, raw) for ident, raw in rows.items()}


def scope_exempt(path: str, tree: Path, report: str) -> bool:
    """Whether a path a worker changed is outside every unit's scope rules.

    Notes under ``.superpowers/`` and the run's report, when it lies in the
    worktree, may change in any unit. ``path`` is relative to ``tree``. The
    hook and the integrator both ask this, so a path the hook allows is
    never what blocks a merge.
    """
    if path.startswith(NOTES):
        return True
    return bool(report) and (tree / path).resolve() == Path(report).resolve()


def integrator_path(path: str, integrator_paths: Sequence[str]) -> bool:
    """Whether a repo-relative path belongs to the integrator."""
    posix = PurePosixPath(path)
    return any(
        path == shared or posix.full_match(shared) for shared in integrator_paths
    )


def in_scope(
    path: str,
    unit: Unit,
    scope: ModuleMap | frozenset[str] | None,
    integrator_paths: Sequence[str],
    is_integrator: bool,
) -> bool:
    """Whether a unit's worker may change a repo-relative path.

    Integrator paths are the integrator's alone. A bound unit uses exact paths.
    An unbound unit uses its modules and their associated tests.
    """
    if integrator_path(path, integrator_paths):
        return is_integrator
    if isinstance(scope, frozenset):
        return path in scope
    if scope is None:
        return False
    found = scope.module_of(path)
    if found in unit.modules:
        return True
    return found in (UNASSIGNED, TESTS_MODULE) and _test_in_scope(
        path, unit, scope, found
    )


def _test_in_scope(path: str, unit: Unit, scope: ModuleMap, path_module: str) -> bool:
    posix = PurePosixPath(path)
    for rule in scope.rules:
        if any(posix.full_match(glob) for glob in rule.tests):
            return rule.name in unit.modules
    return any(
        is_test_for(path, module, path_module=path_module, test_globs=scope.test_globs)
        for module in unit.modules
    )


def scope_label(unit: Unit, files: frozenset[str] | None) -> str:
    return "named files" if files is not None else f"modules: {', '.join(unit.modules)}"


def outside_scope_text(unit: Unit, files: frozenset[str] | None) -> str:
    return (
        f"Outside unit {unit.id} ({scope_label(unit, files)}). Note what you need "
        "in the ledger with `agent-ops need`, or ask the integrator."
    )


def current_branch(worktree: str) -> str:
    found = run_git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
    return found.strip() if found else ""


def branch_base(worktree: str, run_id: str) -> str | None:
    """The commit a worker branch started from: where it left the run's
    integration branch, or HEAD when there is no integration branch yet."""
    integration = f"refs/heads/{integration_branch(run_id)}"
    if run_git(worktree, "rev-parse", "--verify", "-q", integration) is not None:
        found = run_git(worktree, "merge-base", "HEAD", integration)
    else:
        found = run_git(worktree, "rev-parse", "HEAD")
    return found.strip() if found else None


def changed_paths(worktree: str, base: str) -> list[str] | None:
    """Every tracked path in a worktree that differs from ``base``: staged,
    unstaged and committed changes, both sides of a rename. Untracked files
    are ignored; they count once staged or committed. A file put back to its
    ``base`` content no longer counts. None when git cannot say.
    """
    diff = run_git(worktree, "diff", "--name-only", "--no-renames", "-z", base)
    if diff is None:
        return None
    return sorted({path for path in diff.split("\0") if path})


def scope_changes(repo: Path, worktree: str, base: str) -> list[str] | None:
    """Include untracked verification inputs alongside the tracked diff."""
    tracked = changed_paths(worktree, base)
    if tracked is None:
        return None
    others = run_git(worktree, "ls-files", "--others", "--exclude-standard", "-z")
    if others is None:
        return None
    guard = config_guard_for(repo, ())
    return sorted(
        set(tracked).union(
            path for path in others.split("\0") if path and guard.denies(path)
        )
    )
