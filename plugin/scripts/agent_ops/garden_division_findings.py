"""Each division's Garden finding identities and the Sprawl fail counts last seen."""

from __future__ import annotations

import fcntl
import json
import re
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, NamedTuple, cast

from agent_ops import divisions, paths

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from pathlib import Path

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
        with self._path.with_suffix(".lock").open("a", encoding="utf-8") as handle:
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

    def news(self, division: str, lines: Sequence[str], fresh: set[str]) -> list[str]:
        """The changes, plus each fresh unpushed row the recipient has not had."""
        items = self.changes(division, lines)
        return items + [x for x in lines if x in fresh and x not in items]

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
