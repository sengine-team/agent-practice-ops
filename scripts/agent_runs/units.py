"""Units of a parallel run, the owner's approval of the plan, and the skeleton.

A run gets units when ``agent-runs units init <plan.md>`` reads the plan's
``## Units`` table. Its columns are ``id | title | modules | depends_on |
skeleton | check``: lists are comma-separated, ``-`` or empty means none,
``skeleton`` is yes, no, true or false, and ``check`` is one command in
backticks, split like a shell would. An optional ``## Integrator paths``
bullet list names the files only the integrator writes.

``units.json`` lives in the repo's git common dir, at
``<common>/agent-runs/<run_id>/units.json``, so every worktree sees one copy.
The approval does not: it lives in the state folder, which the hook owns, as
``runs/<run_id>/approval.json``. That file holds the approval time, the plan's
sha, the owner's prompt, a copy of the approved units and their sha, and
``skeleton_ack``, the time of the owner's first prompt after every skeleton
unit was done.

After approval only a unit's ``status`` may change. ``units_check`` lists
every other change, and the hook holds edits while there is one.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from agent_runs import paths
from agent_runs.runs import atomic_write, file_lock, log_event

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

UnitStatus = Literal["todo", "claimed", "done", "blocked"]
STATUSES: tuple[UnitStatus, ...] = ("todo", "claimed", "done", "blocked")
COLUMNS = ("id", "title", "modules", "depends_on", "skeleton", "check")
UNITS_FILE = "units.json"
APPROVAL_FILE = "approval.json"
GIT_SECONDS = 3.0
SHA_PREFIX = 8

UNIT_ID = re.compile(r"[a-z0-9-]+")
_YES = frozenset({"yes", "true"})
_NO = frozenset({"no", "false"})
_NONE = frozenset({"", "-"})
_CODE = re.compile(r"`([^`]+)`")


class _JsonObject(dict[str, object]):
    """What ``json.loads`` builds for each object, so a type check narrows it."""


@dataclass
class Unit:
    """One row of the plan's ``## Units`` table, with its current status."""

    id: str
    title: str
    modules: list[str]
    depends_on: list[str]
    skeleton: bool
    check: list[str]
    status: UnitStatus = "todo"


@dataclass
class Units:
    """The contents of ``units.json``."""

    run: str
    plan: str  # relative to the units repo
    plan_sha: str
    integrator_paths: list[str]
    units: list[Unit]


@dataclass
class Approval:
    """The owner's approval of a plan, kept only in the state folder."""

    time: float
    plan_sha: str
    prompt: str
    units: Units
    units_sha: str
    skeleton_ack: float | None = None


@dataclass(frozen=True)
class PlanState:
    """What the hook read for a run with units.

    ``held`` says why edits and commits are held; it is empty when the plan
    is approved and ``units.json`` matches the approved copy.
    """

    held: str
    units: Units | None
    approval: Approval | None


# ---------------------------------------------------------------- locations


def _git(cwd: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            timeout=GIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


def git_toplevel(folder: Path) -> Path | None:
    """The working tree that holds ``folder``, or None outside git."""
    found = _git(folder, "rev-parse", "--show-toplevel")
    return Path(found) if found is not None else None


def units_dir(repo: Path, run_id: str) -> Path | None:
    """``<git common dir>/agent-runs/<run_id>``, or None when git can't say."""
    found = _git(repo, "rev-parse", "--git-common-dir")
    if found is None:
        return None
    common = Path(found)
    if not common.is_absolute():
        common = repo / common
    return Path(common).resolve() / "agent-runs" / run_id


def units_path(repo: Path, run_id: str) -> Path | None:
    folder = units_dir(repo, run_id)
    return folder / UNITS_FILE if folder is not None else None


def approval_path(run_id: str) -> Path:
    return paths.run_dir(run_id) / APPROVAL_FILE


def file_sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def approve_phrase(units: Units) -> str:
    """What the owner types to approve the plan."""
    return f"approve {units.plan_sha[:SHA_PREFIX]}"


# ------------------------------------------------------------ the plan table


def _bad(problem: str) -> ValueError:
    return ValueError(f"The plan's ## Units table: {problem}")


def _cells(line: str) -> list[str]:
    """Split a table row on ``|`` outside backticks."""
    body = line.strip()
    body = body.removeprefix("|")
    body = body.removesuffix("|")
    cells: list[str] = []
    current: list[str] = []
    in_code = False
    for ch in body:
        if ch == "`":
            in_code = not in_code
        if ch == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    cells.append("".join(current).strip())
    return cells


def _section(lines: Sequence[str], heading: str) -> list[str]:
    """The lines under ``## <heading>``, up to the next heading of level 1 or 2."""
    found: list[str] = []
    inside = False
    for line in lines:
        text = line.strip()
        if text.startswith("#") and not text.startswith("###"):
            if inside:
                break
            inside = text.lstrip("#").strip().lower() == heading.lower()
            continue
        if inside:
            found.append(line)
    return found


def _names(cell: str) -> list[str]:
    if cell.strip() in _NONE:
        return []
    return [part.strip().strip("`") for part in cell.split(",") if part.strip()]


def _unit_row(cells: Sequence[str]) -> Unit:
    if len(cells) != len(COLUMNS):
        raise _bad(f"a row has {len(cells)} cells, not {len(COLUMNS)}")
    ident, title, modules, depends, skeleton, check = cells
    if UNIT_ID.fullmatch(ident) is None:
        raise _bad(f"unit id {ident!r} must match [a-z0-9-]+")
    flag = skeleton.strip().lower()
    if flag not in _YES | _NO:
        raise _bad(f"unit {ident}: skeleton must be yes or no, not {skeleton!r}")
    code = _CODE.fullmatch(check.strip())
    if code is None:
        raise _bad(f"unit {ident}: check must be one command in backticks")
    try:
        command = shlex.split(code.group(1))
    except ValueError as exc:
        raise _bad(f"unit {ident}: cannot split its check: {exc}") from exc
    if not command:
        raise _bad(f"unit {ident}: check is empty")
    return Unit(
        id=ident,
        title=title,
        modules=_names(modules),
        depends_on=_names(depends),
        skeleton=flag in _YES,
        check=command,
    )


def _check_graph(found: Sequence[Unit]) -> None:
    ids = [unit.id for unit in found]
    if len(set(ids)) != len(ids):
        raise _bad("unit ids repeat")
    known = set(ids)
    for unit in found:
        for need in unit.depends_on:
            if need not in known or need == unit.id:
                raise _bad(f"unit {unit.id} depends on unknown unit {need!r}")
    done: set[str] = set()
    pending = list(found)
    while pending:
        ready = [u for u in pending if set(u.depends_on) <= done]
        if not ready:
            raise _bad("the units depend on each other in a cycle")
        done.update(u.id for u in ready)
        pending = [u for u in pending if u.id not in done]


def parse_plan(text: str) -> tuple[list[Unit], list[str]]:
    """The units and integrator paths of a plan. Raises ValueError when malformed."""
    lines = text.splitlines()
    rows = [line for line in _section(lines, "Units") if line.strip().startswith("|")]
    if len(rows) < 2:
        raise _bad("not found, or it has no header row and separator")
    header = [cell.lower() for cell in _cells(rows[0])]
    if tuple(header) != COLUMNS:
        raise _bad(f"the columns must be {' | '.join(COLUMNS)}")
    if set(rows[1].replace("|", "").strip()) - set("-: "):
        raise _bad("the second row must be the separator, such as |---|")
    found = [_unit_row(_cells(row)) for row in rows[2:]]
    if not found:
        raise _bad("it lists no units")
    _check_graph(found)
    integrator: list[str] = []
    for line in _section(lines, "Integrator paths"):
        text_line = line.strip()
        if text_line.startswith(("- ", "* ")):
            integrator.append(text_line[2:].strip().strip("`"))
    return found, integrator


# ------------------------------------------------------------------- reading


def _load_object(path: Path) -> _JsonObject | None:
    try:
        raw: object = json.loads(path.read_text(), object_pairs_hook=_JsonObject)
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, _JsonObject) else None


def _text(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(key)
    return value


def _texts(data: Mapping[str, object], key: str) -> list[str]:
    value = data.get(key)
    if not isinstance(value, list):
        raise ValueError(key)
    items = cast("list[object]", value)  # json.loads gives list[Unknown]
    if not all(isinstance(item, str) for item in items):
        raise ValueError(key)
    return [str(item) for item in items]


def _number(data: Mapping[str, object], key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(key)
    return float(value)


def _status(value: object) -> UnitStatus:
    for status in STATUSES:
        if value == status:
            return status
    raise ValueError("status")


def _unit_from(raw: object) -> Unit:
    if not isinstance(raw, _JsonObject):
        raise ValueError("unit")
    skeleton = raw.get("skeleton")
    if not isinstance(skeleton, bool):
        raise ValueError("skeleton")
    return Unit(
        id=_text(raw, "id"),
        title=_text(raw, "title"),
        modules=_texts(raw, "modules"),
        depends_on=_texts(raw, "depends_on"),
        skeleton=skeleton,
        check=_texts(raw, "check"),
        status=_status(raw.get("status")),
    )


def _units_from(data: Mapping[str, object]) -> Units:
    rows = data.get("units")
    if not isinstance(rows, list):
        raise ValueError("units")
    return Units(
        run=_text(data, "run"),
        plan=_text(data, "plan"),
        plan_sha=_text(data, "plan_sha"),
        integrator_paths=_texts(data, "integrator_paths"),
        units=[_unit_from(row) for row in cast("list[object]", rows)],
    )


def _units_json(units: Units) -> str:
    data = asdict(units)
    ordered = {
        "run": data["run"],
        "plan": data["plan"],
        "plan_sha": data["plan_sha"],
        "approved": None,  # approval lives in the state folder, never here
        "integrator_paths": data["integrator_paths"],
        "units": data["units"],
    }
    return json.dumps(ordered, indent=1)


def _sha_of(units: Units) -> str:
    text = json.dumps(asdict(units), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def load_units(repo: Path, run_id: str) -> Units | None:
    """A run's ``units.json``, or None when missing or malformed."""
    path = units_path(repo, run_id)
    data = _load_object(path) if path is not None else None
    if data is None:
        return None
    try:
        return _units_from(data)
    except ValueError:
        return None


def save_units(repo: Path, run_id: str, units: Units) -> None:
    path = units_path(repo, run_id)
    if path is None:
        raise ValueError(f"{repo} is not a git repo")
    with file_lock(path):
        atomic_write(path, _units_json(units))


def init_units(plan_file: Path, run_id: str) -> tuple[Path, Units]:
    """Write ``units.json`` from a plan; returns the repo and the units.

    Raises ValueError when the plan is outside git or its table is malformed.
    """
    try:
        raw = plan_file.read_bytes()
    except OSError as exc:
        raise ValueError(f"Cannot read {plan_file}: {exc.strerror}") from exc
    found, integrator = parse_plan(raw.decode(errors="replace"))
    repo = git_toplevel(plan_file.parent)
    if repo is None:
        raise ValueError(f"{plan_file} is not in a git repo")
    repo = repo.resolve()
    units = Units(
        run=run_id,
        plan=plan_file.resolve().relative_to(repo).as_posix(),
        plan_sha=hashlib.sha256(raw).hexdigest(),
        integrator_paths=integrator,
        units=found,
    )
    save_units(repo, run_id, units)
    return repo, units


def load_approval(run_id: str) -> Approval | None:
    """The recorded approval, or None when there is none or it is unreadable."""
    data = _load_object(approval_path(run_id))
    if data is None:
        return None
    approved = data.get("units")
    ack = data.get("skeleton_ack")
    try:
        if not isinstance(approved, _JsonObject):
            raise ValueError("units")
        return Approval(
            time=_number(data, "time"),
            plan_sha=_text(data, "plan_sha"),
            prompt=_text(data, "prompt"),
            units=_units_from(approved),
            units_sha=_text(data, "units_sha"),
            skeleton_ack=None if ack is None else _number(data, "skeleton_ack"),
        )
    except ValueError:
        return None


def _save_approval(run_id: str, approval: Approval) -> None:
    atomic_write(approval_path(run_id), json.dumps(asdict(approval), indent=1))


# ------------------------------------------------------------------ checking


def plan_changed(repo: Path, units: Units) -> bool:
    """Whether the plan file differs from the one ``units init`` read."""
    return file_sha(repo / units.plan) != units.plan_sha


def diff_units(approved: Units, current: Units) -> list[str]:
    """One line per change to a field other than a unit's ``status``."""
    lines: list[str] = []
    for spec in fields(Units):
        if spec.name == "units":
            continue
        before, after = getattr(approved, spec.name), getattr(current, spec.name)
        if before != after:
            lines.append(f"{spec.name} changed from {before!r} to {after!r}")
    old = {unit.id: unit for unit in approved.units}
    new: dict[str, Unit] = {}
    for unit in current.units:
        if unit.id in new:
            lines.append(f"unit {unit.id} appears twice")
        new[unit.id] = unit
    lines.extend(f"unit {ident} was removed" for ident in old if ident not in new)
    lines.extend(f"unit {ident} was added" for ident in new if ident not in old)
    for ident, before_unit in old.items():
        after_unit = new.get(ident)
        if after_unit is None:
            continue
        for spec in fields(Unit):
            if spec.name == "status":
                continue
            before, after = (
                getattr(before_unit, spec.name),
                getattr(after_unit, spec.name),
            )
            if before != after:
                lines.append(
                    f"unit {ident}: {spec.name} changed from {before!r} to {after!r}"
                )
    return lines


def units_check(repo: Path, run_id: str) -> list[str]:
    """Every change since approval to a field other than ``status``.

    No approval, an unreadable ``units.json`` or a changed plan file each
    give one line too, so an empty list means the approved plan still holds.
    """
    current = load_units(repo, run_id)
    if current is None:
        return [f"units.json for run {run_id} is missing or unreadable."]
    approval = load_approval(run_id)
    if approval is None:
        return ["The plan has no recorded approval."]
    lines = diff_units(approval.units, current)
    if file_sha(repo / current.plan) != approval.plan_sha:
        lines.append(f"the plan {current.plan} changed after it was approved")
    return lines


def record_approval(repo: Path, run_id: str, prompt_text: str, now: float) -> bool:
    """Record the owner's approval when the prompt is exactly the phrase.

    The prompt, stripped of surrounding whitespace, must be ``approve`` and
    the first 8 characters of the plan's sha, and the plan must not have
    changed since ``units init``. The caller has already judged that the
    prompt came from the owner.
    """
    units = load_units(repo, run_id)
    if units is None or prompt_text.strip() != approve_phrase(units):
        return False
    if plan_changed(repo, units):
        return False
    path = approval_path(run_id)
    with file_lock(path):
        _save_approval(
            run_id,
            Approval(
                time=now,
                plan_sha=units.plan_sha,
                prompt=prompt_text,
                units=units,
                units_sha=_sha_of(units),
            ),
        )
    log_event("plan-approved", run=run_id, plan_sha=units.plan_sha, prompt=prompt_text)
    return True


def skeleton_done(units: Units) -> bool:
    return all(unit.status == "done" for unit in units.units if unit.skeleton)


def record_skeleton_ack(run_id: str, now: float) -> bool:
    """Keep the time of the owner's prompt after the skeleton was done, once."""
    path = approval_path(run_id)
    with file_lock(path):
        approval = load_approval(run_id)
        if approval is None or approval.skeleton_ack is not None:
            return False
        approval.skeleton_ack = now
        _save_approval(run_id, approval)
    log_event("skeleton-ack", run=run_id, at=now)
    return True


def _clear_approval(run_id: str, plan: str) -> None:
    with file_lock(approval_path(run_id)):
        approval_path(run_id).unlink(missing_ok=True)
    log_event("approval-cleared", run=run_id, plan=plan, reason="plan changed")


def plan_state(repo: Path, run_id: str) -> PlanState:
    """Compare the plan and ``units.json`` with the approval, for the hook.

    A plan file that changed since approval clears the approval for good:
    reverting the plan does not bring it back, the owner approves again.
    """
    units = load_units(repo, run_id)
    if units is None:
        return PlanState(
            f"units.json for run {run_id} is missing or unreadable. Restore it, "
            "or run `agent-runs units init <plan.md>` again.",
            None,
            None,
        )
    current_sha = file_sha(repo / units.plan)
    approval = load_approval(run_id)
    cleared = False
    if approval is not None and current_sha != approval.plan_sha:
        _clear_approval(run_id, units.plan)
        approval, cleared = None, True
    if approval is None:
        if current_sha != units.plan_sha:
            held = (
                f"The plan {units.plan} changed after `agent-runs units init`"
                f"{', so its approval was cleared' if cleared else ''}. Run "
                f"`agent-runs units init {units.plan}` again; the owner then "
                "approves it."
            )
        else:
            held = (
                "The plan is not approved yet. The owner approves it by typing: "
                f"{approve_phrase(units)}"
            )
        return PlanState(held, units, None)
    lines = diff_units(approval.units, units)
    if lines:
        held = (
            f"units.json changed after approval: {'; '.join(lines)}. Only a "
            "unit's status may change; restore the rest."
        )
        return PlanState(held, units, approval)
    return PlanState("", units, approval)


def claimable(units: Units, now: float, approval: Approval | None) -> list[str]:
    """The ids of units that may be claimed now, in plan order.

    Nothing is claimable before approval. A unit must be ``todo`` with every
    unit it depends on ``done``. Units that are not the skeleton also wait
    until every skeleton unit is done and the owner sent a prompt after that
    (``skeleton_ack``, which must not lie in the future).
    """
    if approval is None:
        return []
    status = {unit.id: unit.status for unit in units.units}
    acked = approval.skeleton_ack is not None and approval.skeleton_ack <= now
    open_rest = skeleton_done(units) and (
        acked or not any(unit.skeleton for unit in units.units)
    )
    return [
        unit.id
        for unit in units.units
        if unit.status == "todo"
        and all(status.get(need) == "done" for need in unit.depends_on)
        and (unit.skeleton or open_rest)
    ]


def set_status(repo: Path, run_id: str, unit_id: str, status: UnitStatus) -> bool:
    """Change one unit's status under the units lock; False when it is unknown."""
    path = units_path(repo, run_id)
    if path is None:
        return False
    with file_lock(path):
        units = load_units(repo, run_id)
        if units is None:
            return False
        for unit in units.units:
            if unit.id == unit_id:
                unit.status = status
                atomic_write(path, _units_json(units))
                return True
    return False
