"""Owner-paused divisions, which the tick and its timer jobs leave untouched."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import desk_hook, divisions, divisions_match

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Iterable, Mapping, Sequence

STORE = "paused-divisions.json"
PAUSE_NOTICE = (
    "Division paused: no new dispatch; let running workers finish to their next"
    " checkpoint; record state; do not restart services."
)
RESUME_NOTICE = (
    "Division resumed: the division is active. Earlier division pause notices"
    " are superseded. Pick up pending handoffs and ready work now. Respect any"
    " merge holds that remain open."
)
# The notices a timed pass still types into a paused desk.
TIMED_NOTICES = (PAUSE_NOTICE, RESUME_NOTICE)


def timed_hold(timed: bool) -> tuple[str, ...]:
    """What ``flush_pointers`` holds back by: nothing unless ``timed``."""
    return TIMED_NOTICES if timed else ()


class RunPlace(Protocol):
    """The parts of a run record that name its repository."""

    @property
    def units_repo(self) -> str | None: ...
    @property
    def repos(self) -> Sequence[str]: ...


def _store(*, preempted: bool = False) -> Path:
    return divisions.state_path() / ("preempted-divisions.json" if preempted else STORE)


def _rows(path: Path, *, strict: bool = False) -> dict[str, float]:
    found: dict[str, float] = {}
    read = divisions.read_json_list_strict if strict else divisions.read_json_list
    for row in read(path):
        name, since = row.get("division"), row.get("since")
        if isinstance(name, str) and name:
            found[name] = float(since) if isinstance(since, int | float) else 0.0
    return found


def require_readable() -> None:
    """Raise before a change that the pause stores would have to record."""
    for preempted in (False, True):
        _ = _rows(_store(preempted=preempted), strict=True)


def paused(*, owner_only: bool = False) -> frozenset[str]:
    """The paused division names; a missing or unreadable store pauses none."""
    owner = frozenset(_rows(_store()))
    return owner if owner_only else owner.union(_rows(_store(preempted=True)))


def run_division(
    run: RunPlace, *, known: Mapping[str, divisions.Division] | None = None
) -> str:
    """The configured division a run's repository belongs to, or ``""``."""
    repo = run.units_repo or next(iter(run.repos), "")
    if not repo:
        return ""
    known = divisions.load_divisions() if known is None else known
    found = divisions_match.resolve_division(Path(repo), known)
    return "" if found.standalone else found.name


def run_paused(run: RunPlace, held: frozenset[str] | None = None) -> bool:
    """Whether ``run`` belongs to a paused division."""
    names = paused() if held is None else held
    return bool(names) and run_division(run) in names


def unpaused[R: RunPlace](runs: Iterable[R]) -> list[R]:
    """Drop the runs whose division is paused, reading the store once."""
    held = paused()
    if not held:
        return list(runs)
    known = divisions.load_divisions()
    return [run for run in runs if run_division(run, known=known) not in held]


def skip_line(run: RunPlace, run_id: str) -> str:
    """Why a targeted tick leaves ``run`` alone, or ``""`` when it may tick."""
    if not run_paused(run):
        return ""
    return f"Run {run_id} skipped because division {run_division(run)} is paused."


def canonical(query: str) -> str:
    """Resolve a division name or short label to its configured name."""
    name = query.strip()
    if name.casefold() == divisions.OVERSEE_DIVISION:
        return divisions.OVERSEE_DIVISION
    found = divisions.find_division(name, divisions.load_divisions())
    return found.name if found is not None else name


def change(
    names: Sequence[str],
    *,
    pause: bool,
    now: float,
    preempted: bool = False,
) -> list[str]:
    """Pause or resume each named division; return one line per name."""
    known = divisions.load_divisions()
    lines: list[str] = []
    path = _store(preempted=preempted)
    path.parent.mkdir(parents=True, exist_ok=True)
    # A later owner pause or preemption must wait for the preceding wake.
    # Keep the store lock separate so notice callbacks can read the new state.
    with divisions.file_lock(_store().with_name("division-transitions")):
        with divisions.file_lock(_store()):
            previously_paused = paused()
            rows = _rows(path, strict=True)
            for name in dict.fromkeys(canonical(n) for n in names if n.strip()):
                lines.append(_apply(rows, name, pause=pause, now=now))
                if name not in known and name != divisions.OVERSEE_DIVISION:
                    lines.append(f"  warning: {name} is not a configured division")
            divisions.write_json_list(
                path, [{"division": k, "since": v} for k, v in sorted(rows.items())]
            )
            now_paused = paused()
            resumed = previously_paused - now_paused
            held = now_paused - previously_paused if pause else frozenset[str]()
        lines += desk_hook.settle(held, resumed, PAUSE_NOTICE, RESUME_NOTICE)
    return lines


def _apply(rows: dict[str, float], name: str, *, pause: bool, now: float) -> str:
    if name == divisions.OVERSEE_DIVISION:
        return f"{name}: never paused; General Staff always runs."
    if not pause:
        was = rows.pop(name, None) is not None
        return f"{name}: resumed." if was else f"{name}: was not paused."
    if name in rows:
        return f"{name}: already paused."
    rows[name] = now
    return f"{name}: paused."


def register(cmd: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Add ``pause``, ``resume`` and ``paused`` under ``agent-ops divisions``."""
    sub = cmd.add_subparsers(dest="pause_cmd")
    for verb in ("pause", "resume"):
        one = sub.add_parser(verb, help=f"{verb} automatic work pickup for a division")
        _ = one.add_argument("names", nargs="+", metavar="DIVISION")
    listed = sub.add_parser("paused", help="list paused divisions")
    _ = listed.add_argument("--json", action="store_true", dest="pause_json")
    return cmd


def cmd_args(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    """Run one ``divisions pause|resume|paused`` command."""
    verb = str(getattr(args, "pause_cmd", ""))
    if verb == "paused":
        rows = _rows(_store(preempted=True)) | _rows(_store())
        if getattr(args, "pause_json", False):
            out(json.dumps({"paused": sorted(rows)}))
            return 0
        listed = [
            f"{k} (since {time.strftime('%F %R', time.localtime(v))})"
            for k, v in sorted(rows.items())
        ]
        out("Paused: " + ", ".join(listed) if listed else "No divisions are paused.")
        return 0
    names: list[str] = list(getattr(args, "names", []))
    for line in change(names, pause=verb == "pause", now=time.time()):
        out(line)
    return 0
