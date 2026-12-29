"""Each division's Garden finding identities and the Sprawl fail counts last seen."""

from __future__ import annotations

import fcntl
import json
import re
from contextlib import contextmanager
from typing import TYPE_CHECKING, NamedTuple, TypedDict, cast

from agent_ops import divisions, paths

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence, Set
    from pathlib import Path

# The fields detectors count with. Every other number, such as a PR number or a
# unit instance, is part of what the finding is about. The origin tip that
# archives were compared with moves on every push.
_COUNTERS = re.compile(
    "|".join(
        (
            r"\b[0-9a-f]{40,64}(?=, \d+ ancestors, )",
            r'(?<= x)\d+(?=$|, | "| —)',  # occurrence counts
            r"\d+(?=d old\)$)",  # stale decision age
            r"(?<= is )[\d,]+(?= commits ahead| bytes)",
            r"\d+(?= ancestors,| need review$)",
            r"\d+(?= independent handoff)|(?<=\()\d+(?= more\))",
            r"\d+(?= conflict record)|\d+(?= repo\(s\))",
            r"\d+(?= old snapshot| old agy bundle)|[\d.]+ [KM]B(?=\)$)",
            r"(?<=reversals=)\d+|(?<=conflicts=)\d+",
            r"(?<=p50=)[\d.]+[smh]|(?<=p90=)[\d.]+[smh]|(?<=\(n=)\d+",
            r"(?<=low hit rate )[\d.]+|\d+(?= turns,)",
            r"[\d,]+(?= uncached /| total input\))",
            r"(?<=progress for )\d+(?=s,)|(?<=sampled )\d+(?=s ago)",
        )
    )
)
_SPRAWL = re.compile(r"^(?P<repo>.+): sprawl (?P<fails>\d+) fail, \d+ warn$")
_UNAVAILABLE = re.compile(r"^(?P<repo>.+): Sprawl check unavailable \(exit \d+\)$")
_SPRAWL_IDENT = ": sprawl fail"
FORGET_AFTER = 7 * 86400


def identity(line: str) -> tuple[str, int | None]:
    """A finding's identity with its counts blanked, and its Sprawl fail count."""
    match = _SPRAWL.match(line)
    if match is not None:
        return f"{match['repo']}{_SPRAWL_IDENT}", int(match["fails"])
    return _COUNTERS.sub("#", line), None


def _totals(lines: Sequence[str]) -> dict[str, int | None]:
    """Each identity's fail count, summed over repositories that share a name."""
    totals: dict[str, int | None] = {}
    for line in lines:
        ident, fails = identity(line)
        totals[ident] = None if fails is None else fails + (totals.get(ident) or 0)
    return totals


def _unavailable(lines: Sequence[str]) -> set[str]:
    return {m["repo"] for line in lines if (m := _UNAVAILABLE.match(line))}


@contextmanager
def held(path: Path) -> Generator[None]:
    """Hold an exclusive lock on the sidecar ``.lock`` file of ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


class _Seen(NamedTuple):
    fails: int | None
    at: float


class _Record(NamedTuple):
    generation: int
    rows: dict[str, _Seen]


class Scan(NamedTuple):
    """One division's findings from one run, and the repositories it read."""

    lines: Sequence[str]
    now: float
    checked: Set[str] = frozenset()


class _StoredSeen(TypedDict):
    fails: int | None
    at: float


class _StoredRecord(TypedDict):
    generation: int
    rows: dict[str, _StoredSeen]


def _sprawl_idents(repos: Set[str]) -> set[str]:
    return {f"{name}{_SPRAWL_IDENT}" for name in repos}


_UNSEEN = _Seen(None, 0.0)


def _stored_fails(
    fails: int | None, before: int | None, *, told: bool, partial: bool
) -> int | None:
    """Keep the old count for an unsent rise, or a total missing a repository."""
    if fails is None or before is None:
        return fails
    keep = fails > before if not told else partial and before > fails
    return before if keep else fails


class Observed:
    """Each division's finding identities and the Sprawl fail counts last seen.

    Garden tells a division only of a new identity or a rising fail count.
    Warning counts, occurrence counters and falling fail counts change the
    record silently. A repository checked and found clean loses its fail count.
    Any other missing identity, such as after a check that timed out, keeps its
    record for ``FORGET_AFTER`` seconds.
    """

    def __init__(self, state_dir: Path | None = None) -> None:
        base = paths.state_dir() if state_dir is None else state_dir
        self._path: Path = base / "garden" / "division-findings.json"
        self._data: dict[str, _Record] = {}

    @contextmanager
    def locked(self) -> Generator[None]:
        """Hold the record for one compare, queue and store."""
        with held(self._path):
            self._data = self._load()
            yield

    def _load(self) -> dict[str, _Record]:
        """The stored records, or none when the file is missing or damaged."""
        try:
            data = cast(
                "dict[str, _StoredRecord]",
                json.loads(self._path.read_text(encoding="utf-8")),
            )
            return {
                div: _Record(
                    int(rec["generation"]),
                    {
                        k: _Seen(v["fails"], float(v["at"]))
                        for k, v in rec["rows"].items()
                    },
                )
                for div, rec in data.items()
            }
        except (FileNotFoundError, ValueError, TypeError, KeyError, AttributeError):
            return {}

    def _live(self, division: str, now: float) -> dict[str, _Seen]:
        rows = self._data.get(division, _Record(0, {})).rows
        return {k: v for k, v in rows.items() if now - v.at < FORGET_AFTER}

    def generation(self, division: str, now: float) -> int:
        """The number in ``division``'s next notice key.

        It rises with each queued notice. A lost record restarts from the clock,
        which is past any number an earlier record reached.
        """
        return self._data.get(division, _Record(0, {})).generation or int(now)

    def changes(self, division: str, lines: Sequence[str], *, now: float) -> list[str]:
        """The lines worth telling ``division``, with a fail delta where it rose."""
        seen = self._live(division, now)
        out = [x for x in lines if identity(x)[0] not in seen]
        for ident, fails in _totals(lines).items():
            before = seen.get(ident, _UNSEEN).fails
            if fails is not None and before is not None and fails > before:
                repo = ident.removesuffix(_SPRAWL_IDENT)
                out.append(
                    f"{repo}: sprawl fails {before}->{fails} (+{fails - before})"
                )
        return out

    def news(
        self, division: str, lines: Sequence[str], fresh: set[str], *, now: float
    ) -> list[str]:
        """The changes, plus each fresh unpushed row the recipient has not had."""
        items = self.changes(division, lines, now=now)
        return items + [x for x in lines if x in fresh and x not in items]

    def record(
        self, division: str, scan: Scan, *, told: bool, queued: bool = False
    ) -> None:
        """Store what ``division`` now shows.

        When the notice was not queued, keep the old record for new identities
        and rising counts, so the next run tries again.
        """
        lines, now, checked = scan
        live = self._live(division, now)
        unavailable = _unavailable(lines)
        clean = _sprawl_idents(checked - unavailable)
        partial = _sprawl_idents(unavailable)
        rows = {k: v for k, v in live.items() if k not in clean}
        for ident, fails in _totals(lines).items():
            if ident not in live and not told:
                continue
            old = live.get(ident, _UNSEEN).fails
            kept = _stored_fails(fails, old, told=told, partial=ident in partial)
            rows[ident] = _Seen(kept, now)
        generation = self.generation(division, now) + queued
        self._data[division] = _Record(generation, rows)
        data = {
            div: {
                "generation": rec.generation,
                "rows": {k: v._asdict() for k, v in sorted(rec.rows.items())},
            }
            for div, rec in sorted(self._data.items())
        }
        divisions.atomic_write(self._path, json.dumps(data, indent=1) + "\n")
