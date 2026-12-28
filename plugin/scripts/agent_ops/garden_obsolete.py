"""Messages Garden need not count or send again, and the division notices it routes."""

from __future__ import annotations

import fcntl
import json
import re
from contextlib import contextmanager, suppress
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, cast

from agent_ops import (
    divisions,
    garden_escalation_evidence,
    garden_report,
    paths,
    wake,
)
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree import load_worktrees

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.garden_report import GardenOptions
    from agent_ops.garden_scan import GardenScope


def _nothing_to_commit(worktree: Path, git: Runner) -> bool:
    """True for a checkout with no visible changes.

    A removed worktree needs proof, which ``obsolete_decision_receipts`` checks.
    """
    if not (worktree / ".git").exists():
        return False
    found = git(
        ["-C", str(worktree), "status", "--porcelain", "--untracked-files=normal"]
    )
    return found.returncode == 0 and not found.stdout.strip()


def obsolete_receipts(state_dir: Path) -> set[str]:
    """Cleared decision dialogs, and commit reminders with nothing left to commit.

    A reminder closes only when the dispatch is recorded ``merged`` and its
    worktree is gone or clean.
    """
    git = make_runner("git")
    merged = {
        wake.receipt_id(f"dispatch:{rec.dispatch_id}", "", f"clean:{rec.dispatch_id}")
        for rec in load_worktrees(state_dir)
        if rec.status == "merged" and _nothing_to_commit(Path(rec.worktree), git)
    }
    return wake.obsolete_decision_receipts(state_dir) | merged


class Notices:
    """Which recipient has been told about which unpushed repository."""

    def __init__(self, unpushed: Mapping[str, str | None]) -> None:
        self._path: Path = paths.state_dir() / "garden" / "unpushed-told"
        # Clones may share a row. A clean repository has none and starts over.
        self._rows: set[tuple[str | None, str]] = {
            (row, key) for key, row in unpushed.items()
        }
        clean = {key for row, key in self._rows if row is None}
        text = ""
        with suppress(FileNotFoundError):
            text = self._path.read_text(encoding="utf-8")
        # One "recipient<tab>repository" per line.
        self._told: set[str] = {
            line for line in text.splitlines() if line.partition("\t")[2] not in clean
        }
        self.record("", [])

    def untold(self, who: str, lines: Sequence[str]) -> list[str]:
        """The lines, without the unpushed rows ``who`` has already had."""
        new = {row for row, key in self._rows if f"{who}\t{key}" not in self._told}
        had = dict(self._rows).keys() - new
        return [x for x in lines if x not in had]

    def fresh(self, who: str, lines: Sequence[str]) -> set[str]:
        """The unpushed rows in ``lines`` that ``who`` has not had."""
        had = {row for row, key in self._rows if f"{who}\t{key}" in self._told}
        return {
            r for r, _ in self._rows if r is not None and r in lines and r not in had
        }

    def record(self, who: str, lines: Sequence[str]) -> None:
        """Remember that ``who`` has had these lines."""
        self._told |= {f"{who}\t{key}" for row, key in self._rows if row in lines}
        text = "".join(f"{line}\n" for line in sorted(self._told))
        divisions.atomic_write(self._path, text)


# Whole-number tokens and trailing ``xN`` counters change between scans; digits
# inside names such as ``x-c1`` or ``d-20261228-2204-f4b4`` do not.
_VOLATILE = re.compile(r"(?<![\w.-])x?\d[\d,]*(?![\w.-])")
_SPRAWL = re.compile(r"^(?P<repo>.+): sprawl (?P<fails>\d+) fail, \d+ warn$")
FORGET_AFTER = 7 * 86400


def identity(line: str) -> tuple[str, int | None]:
    """A finding's identity with its counts blanked, and its Sprawl fail count."""
    match = _SPRAWL.match(line)
    if match is not None:
        return f"{match['repo']}: sprawl fail", int(match["fails"])
    return _VOLATILE.sub("#", line), None


class _Seen(NamedTuple):
    fails: int | None
    at: float


class _Record(NamedTuple):
    generation: int
    rows: dict[str, _Seen]


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _parse(raw: object) -> _Record:
    if not isinstance(raw, dict):
        return _Record(0, {})
    record = cast("dict[str, object]", raw)
    rows: dict[str, _Seen] = {}
    found = record.get("rows")
    for ident, row in cast(
        "dict[object, object]", found if isinstance(found, dict) else {}
    ).items():
        if not isinstance(row, dict):
            continue
        fields = cast("dict[str, object]", row)
        fails, at = _number(fields.get("fails")), _number(fields.get("at"))
        rows[str(ident)] = _Seen(None if fails is None else int(fails), at or 0.0)
    generation = _number(record.get("generation"))
    return _Record(0 if generation is None else int(generation), rows)


class Observed:
    """Each division's finding identities and the Sprawl fail counts last seen.

    Garden tells a division only of a new identity or a rising fail count.
    Warning counts, occurrence counters and falling fail counts change the
    record silently. An identity missing from a scan, such as a repository
    whose check timed out, keeps its record for ``FORGET_AFTER`` seconds.
    """

    def __init__(self, state_dir: Path | None = None) -> None:
        base = paths.state_dir() if state_dir is None else state_dir
        self._path: Path = base / "garden" / "division-findings.json"
        self._data: dict[str, _Record] = {}

    @contextmanager
    def locked(self) -> Generator[None]:
        """Hold the record for one compare, queue and store."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.with_suffix(".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self._data = self._load()
            yield

    def _load(self) -> dict[str, _Record]:
        with suppress(FileNotFoundError, ValueError):
            data: object = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                items = cast("dict[object, object]", data).items()
                return {str(div): _parse(raw) for div, raw in items}
        return {}

    def generation(self, division: str) -> int:
        """How many notices ``division`` has been sent; part of the notice key."""
        return self._data.get(division, _Record(0, {})).generation

    def changes(self, division: str, lines: Sequence[str]) -> list[str]:
        """The lines worth telling ``division``, with a fail delta where it rose."""
        seen = self._data.get(division, _Record(0, {})).rows
        out: list[str] = []
        for line in lines:
            ident, fails = identity(line)
            if ident not in seen:
                out.append(line)
                continue
            before = seen[ident].fails
            if fails is not None and before is not None and fails > before:
                repo = ident.removesuffix(": sprawl fail")
                out.append(
                    f"{repo}: sprawl fails {before}->{fails} (+{fails - before})"
                )
        return out

    def record(
        self, division: str, lines: Sequence[str], *, told: bool, now: float
    ) -> None:
        """Store what ``division`` now shows.

        When the notice was not queued, keep the old record for new identities
        and rising counts, so the next run tries again.
        """
        old = self._data.get(division, _Record(0, {}))
        rows = {k: v for k, v in old.rows.items() if now - v.at < FORGET_AFTER}
        for line in lines:
            ident, fails = identity(line)
            before = old.rows.get(ident)
            if told:
                rows[ident] = _Seen(fails, now)
            elif before is not None:
                kept = before.fails
                rose = fails is not None and kept is not None and fails > kept
                rows[ident] = _Seen(kept if rose else fails, now)
        bump = told and bool(self.changes(division, lines))
        self._data[division] = _Record(old.generation + bump, rows)
        data = {
            div: {
                "generation": rec.generation,
                "rows": {k: v._asdict() for k, v in sorted(rec.rows.items())},
            }
            for div, rec in sorted(self._data.items())
        }
        divisions.atomic_write(self._path, json.dumps(data, indent=1) + "\n")


def notify_division(
    div: divisions.Division,
    items: list[str],
    moment: float,
    report: Path,
    generation: int = 0,
) -> bool | None:
    """Queue the notice: False when that failed, None when it was queued before.

    ``generation`` makes each sent notice's key new, so the same text after a
    fall and a second rise is still sent, while a retry reuses its key.
    """
    sig = "\n".join(sorted(set(items)))
    digest = sha256(sig.encode()).hexdigest()[:12]
    key = f"garden-div:{div.name}:{generation}:{digest}"
    body = route_body(items, report)
    if wake.has_notice(div.name, body, key):
        return None
    opts = wake.WakeOptions(key=key, now=moment, pointer=True)
    res = wake.wake_agent(divisions.agent_name(div), body, division=div.name, opts=opts)
    # add_handoff starts the division's sleeping desk for the new inbox item.
    return res.outcome == "queued"


MAX_ROUTED_FINDINGS = 10


def route_body(items: list[str], report: Path) -> str:
    """Carry the findings themselves, so the lead can act without opening the digest."""
    shown = [f"- {line}" for line in items[:MAX_ROUTED_FINDINGS]]
    if len(items) > MAX_ROUTED_FINDINGS:
        shown.append(f"- ... {len(items) - MAX_ROUTED_FINDINGS:,} more in the digest")
    return "\n".join(
        [
            f"Garden: {len(items)} new finding(s) for this division:",
            *shown,
            f"Digest: {report}",
        ]
    )


def notify_divisions(
    cfg: GardenOptions,
    report_path: Path,
    scope: GardenScope,
    by_div: dict[str, list[str]],
    notices: Notices,
) -> bool:
    target_div, loaded = scope.target, scope.loaded
    # Without --notify, an explicit output (such as --escalate) routes nothing.
    explicit = cfg.output is not None and (target_div is None or not cfg.notify)
    if not loaded or explicit:
        return False
    held = wake.paused_divisions()
    targets = [target_div] if target_div is not None else list(loaded.values())
    notified = False
    for div in targets:
        if div.name in held:
            continue
        raw = (
            garden_report.scoped_findings(div, by_div, loaded)
            if target_div is not None
            else by_div.get(div.name, [])
        )
        div_report = (
            report_path
            if target_div is not None
            else paths.state_dir() / "garden" / "divisions" / f"{div.name}.md"
        )
        if tell_division(div, raw, scope=scope, report=div_report, notices=notices):
            notified = True
    return notified


def tell_division(
    div: divisions.Division,
    raw: list[str],
    *,
    scope: GardenScope,
    report: Path,
    notices: Notices,
) -> bool:
    """Queue what ``div`` has not had yet, and remember it once queued."""
    notifiable = list(filter(garden_escalation_evidence.notifiable, raw))
    observed = Observed()
    untold = notices.untold(div.name, notifiable)
    with observed.locked():
        # An unpushed row the recipient has not had is news even if seen before.
        items = observed.changes(div.name, untold)
        fresh = notices.fresh(div.name, untold)
        items += [x for x in untold if x in fresh and x not in items]
        if not items:
            observed.record(div.name, notifiable, told=True, now=scope.now)
            return False
        gen = observed.generation(div.name)
        sent = notify_division(div, items, scope.now, report, gen)
        if sent is not False:
            notices.record(div.name, untold)
        observed.record(div.name, notifiable, told=sent is not False, now=scope.now)
    return sent is True
