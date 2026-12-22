"""Per-unit verdicts and the append-only receipt store."""

from __future__ import annotations

import json
from dataclasses import asdict
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeIs

from agent_ops.divisions import file_lock, read_json_lines
from agent_ops.jsontypes import is_list, loads_object
from agent_ops.verification_link_store import state_root

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.verification_scratch import CheckResult

type Verdict = Literal[
    "not-run", "unchecked", "regressed", "missing", "partial", "unlinked", "shipped"
]
FAILING: frozenset[str] = frozenset(
    {"unchecked", "missing", "partial", "regressed", "unlinked"}
)
# Verdicts that say nothing about the unit, so they never replace an earlier one.
_UNDECIDED = frozenset({"not-run", "unchecked"})
# A regressed unit was shipped once and stays owed until it ships again.
SHIPPED_BEFORE = frozenset({"shipped", "regressed"})


def shipped_units(verdicts: object) -> set[str]:
    """The unit ids that a stored ``{unit: verdict}`` object shows as shipped."""
    rows = rows_of([verdicts])
    return (
        {u for u, said in rows[0].items() if said in SHIPPED_BEFORE} if rows else set()
    )


def verdict(
    results: tuple[CheckResult, ...], *, linked: bool, previously_shipped: bool
) -> Verdict:
    """Apply the plan's verdict table; the first row that matches wins."""
    ran = [r for r in results if r.outcome != "not-run"]
    if not ran:
        return "not-run"
    if any(r.incomplete for r in ran) and all(
        r.incomplete or r.outcome == "pass" for r in ran
    ):
        return "unchecked"
    passed = sum(r.outcome == "pass" for r in ran)
    if not passed:
        current: Verdict = "missing"
    elif passed < len(ran):
        current = "partial"
    elif not linked:
        current = "unlinked"  # The checks pass; no commit is tied to the unit.
    else:
        current = "shipped"
    if previously_shipped and current != "shipped":
        return "regressed"
    return current


def check_row(result: CheckResult) -> dict[str, object]:
    return asdict(result)


def receipts_path() -> Path:
    return state_root() / "verification" / "receipts.jsonl"


def append_receipt(receipt: dict[str, object]) -> None:
    path = receipts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(receipt, sort_keys=True)
    with file_lock(path), path.open("a", encoding="utf-8") as handle:
        _ = handle.write(f"{line}\n")


def read_receipts() -> list[dict[str, object]]:
    """Every receipt, oldest first."""
    return [dict(row) for row in read_json_lines(receipts_path())]


def _own_path(repo: Path) -> Sequence[str]:
    return (str(repo),)


def _strict_rows() -> list[dict[str, object]]:
    """Every receipt; a damaged ledger raises instead of losing history."""
    path = receipts_path()
    if not path.exists():
        return []
    try:
        with file_lock(path):
            lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read the receipts ledger {path}: {exc}") from exc
    found: list[dict[str, object]] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        if (row := loads_object(line)) is None:
            raise ValueError(f"damaged receipts ledger {path}, line {number}")
        found.append(dict(row))
    return found


def receipts_for(
    repo: str, plan: str, identity: Callable[[Path], Sequence[str]] = _own_path
) -> list[dict[str, object]]:
    """Receipts for one plan, oldest first.

    ``identity`` names the repository of a checkout. A receipt that stored its
    names when written is matched on those, so its checkout may be gone.
    """
    key = cache(identity)
    wanted = set(key(Path(repo)))

    def names(row: dict[str, object]) -> Sequence[str]:
        stored = row.get("repository")
        if is_list(stored):
            return [str(row.get("repo")), *(n for n in stored if isinstance(n, str))]
        return key(Path(str(row.get("repo"))))

    return [
        row
        for row in _strict_rows()
        if row.get("plan") == plan and not wanted.isdisjoint(names(row))
    ]


def _is_row(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)  # Receipt rows are JSON objects.


def rows_of(value: object) -> list[dict[str, object]]:
    """The JSON-object items of a receipt list field."""
    return [row for row in value if _is_row(row)] if is_list(value) else []


def last_verdicts(receipts: list[dict[str, object]]) -> dict[str, str]:
    """Each unit's verdict in the newest receipt that covered it."""
    found: dict[str, str] = {}
    for receipt in receipts:
        for row in rows_of(receipt.get("units")):
            ident, said = row.get("id"), row.get("verdict")
            if (
                isinstance(ident, str)
                and isinstance(said, str)
                and said not in _UNDECIDED
            ):
                found[ident] = said
    return found
