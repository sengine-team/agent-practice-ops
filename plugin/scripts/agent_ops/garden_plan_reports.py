"""Thirty days of scope checks and completed plan measurements for Garden."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from agent_ops import ledger, paths, units

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


def _rates(
    checks: list[ledger.Entry], verdicts: dict[tuple[object, object], str]
) -> list[str]:
    lines: list[str] = []
    scopes = sorted({str(e.fields.get("scope")) for e in checks})
    for scope in scopes:
        rows = [
            e.fields
            for e in checks
            if e.fields.get("scope") == scope
            and e.fields.get("result") in ("in-scope", "outside")
        ]
        outside = [r for r in rows if r["result"] == "outside"]
        counts = Counter(
            verdicts.get((r["dispatch_id"], r["tip"]), "missing") for r in outside
        )
        false = counts["false"]
        total = false + counts["correct"]
        rate = f"{false}/{total} ({false / total:.1%})" if total else "no verdicts yet"
        lines.append(
            f"- {scope} checked {len(rows)} tips, {len(outside)} outside, {counts['correct']} correct, {false} false, {counts['missing']} without verdict. False reports {rate}."
        )
    missing = Counter(
        str(e.fields.get("reason"))
        for e in checks
        if e.fields.get("result") == "not-checked"
    )
    lines.extend(
        f"- Not checked due to {reason} ({count})"
        for reason, count in sorted(missing.items())
    )
    return lines


def _scope_lines(
    now: float, cutoff: float, allowed: frozenset[str] | None
) -> list[str]:
    checks: dict[tuple[object, object], ledger.Entry] = {}
    verdicts: dict[tuple[object, object], str] = {}
    for entry in ledger.read(paths.state_dir() / "scope-checks"):
        fields = entry.fields
        key = (fields.get("dispatch_id"), fields.get("tip"))
        if not all(isinstance(v, str) and v for v in key) or entry.time > now:
            continue
        if entry.kind == "scope-verdict":
            verdicts[key] = str(fields.get("verdict"))
        if entry.kind == "scope-check" and (
            allowed is None or fields.get("division") in allowed
        ):
            checks.setdefault(key, entry)
    return _rates([e for e in checks.values() if e.time >= cutoff], verdicts)


def _reconciliations(
    repos: Iterable[Path], cutoff: float, now: float
) -> dict[Path, str]:
    runs: dict[Path, str] = {}
    for repo in repos:
        if (store := units.store_dir(repo)) is None:
            continue
        for log in store.glob("*/ledger.jsonl"):
            for entry in ledger.read(log.parent):
                if entry.kind == "plan-reconcile" and cutoff <= entry.time <= now:
                    runs[log.parent] = str(entry.fields.get("result"))
    return runs


def section(now: float, repos: Iterable[Path], allowed: frozenset[str] | None) -> str:
    cutoff = now - 30 * 86400
    lines = _scope_lines(now, cutoff, allowed)
    runs = _reconciliations(repos, cutoff, now)
    counts = Counter(runs.values())
    if not lines and not counts:
        return ""
    lines.append(
        f"- Plan budgets over limit {counts['over']}, not measured {counts['not measured']}."
    )
    return "\n## Sprawl in the last 30 days\n\n" + "\n".join(lines) + "\n"
