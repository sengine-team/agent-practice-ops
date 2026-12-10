"""Event, repo, ledger, and nightly-review scan helpers for ``agent_ops.garden``."""

from __future__ import annotations

import collections
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import runs, sprawl_approvals
from agent_ops.commands import CommandResult, make_runner
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_host import ExecFn

_SPRAWL_FAIL_RE = re.compile(r"(\d+)\s+fail,\s+(\d+)\s+warn")
_ALERT_KINDS = frozenset(
    {"tick-spawn-failed", "hook-error", "config-error", "merge-interrupted"}
)
_LEDGER_KINDS = frozenset({"stall", "block", "collision"})
_LIVE_STATUSES = frozenset({"running", "paused", "draining", "wrapping-up"})
_RECENT_REPO_WINDOW_S = 7 * 86400.0


def default_exec(argv: Sequence[str], cwd: Path | None) -> CommandResult:
    """Invoke a subprocess command, passing repo-root flags for Sprawl and Docs."""
    program = argv[0]
    args = list(argv[1:])
    if cwd is not None and program == "agent-practice-sprawl":
        args = [*args, "--root", str(cwd)]
        return make_runner(
            program,
            seconds=45.0,
            env=sprawl_approvals.check_env(cwd, cwd),
            inherit_env=False,
        )(args)
    if cwd is not None and program == "agent-practice-docs":
        args = [*args, "--repo", str(cwd)]
    return make_runner(program, seconds=45.0)(args)


def _count_jsonl_kinds(
    path: Path, cutoff: float, allowed: frozenset[str]
) -> collections.Counter[str]:
    counts: collections.Counter[str] = collections.Counter()
    if not path.is_file():
        return counts
    for line in path.read_text(encoding="utf-8").splitlines():
        obj = loads_object(line)
        if obj is None:
            continue
        ts = obj.get("ts")
        if isinstance(ts, (int, float)) and float(ts) < cutoff:
            continue
        kind = obj.get("kind")
        if isinstance(kind, str) and kind in allowed:
            counts[kind] += 1
    return counts


def scan_events(events_path: Path, cutoff: float) -> list[str]:
    """Count alert-worthy event kinds in ``events_path`` since ``cutoff``."""
    counts = _count_jsonl_kinds(events_path, cutoff, _ALERT_KINDS)
    return [f"events: {kind} x{count}" for kind, count in counts.most_common()]


def _recent_runs(now: float) -> list[runs.Run]:
    cutoff = now - _RECENT_REPO_WINDOW_S
    return [
        r for r in runs.all_runs() if r.status in _LIVE_STATUSES or r.created >= cutoff
    ]


def default_repos(now: float) -> tuple[Path, ...]:
    """Return ``agent-practice-*`` repos plus all repos with runs in the last 7d."""
    found: set[Path] = set()
    base = Path("/mnt/work/projects")
    if base.is_dir():
        found.update(p for p in base.glob("agent-practice-*") if (p / ".git").exists())
    for run in _recent_runs(now):
        candidates = [*(run.repos or ()), *([run.units_repo] if run.units_repo else [])]
        for raw in candidates:
            path = Path(raw)
            if (path / ".git").exists():
                found.add(path)
    return tuple(sorted(found))


def scan_ledgers(now: float, cutoff: float) -> list[str]:
    """Summarize recent ``stall``, ``block``, and ``collision`` ledger entries."""
    items: list[str] = []
    for run in _recent_runs(now):
        if not run.units_repo:
            continue
        ledger = Path(run.units_repo) / ".git" / "agent-ops" / run.id / "ledger.jsonl"
        counts = _count_jsonl_kinds(ledger, cutoff, _LEDGER_KINDS)
        if counts:
            summary = ", ".join(f"{k} x{v}" for k, v in counts.most_common())
            items.append(f"ledger ({run.title or run.id}): {summary}")
    return items


def scan_repo(repo: Path, run: ExecFn) -> list[str]:
    """Run read-only Sprawl and Docs checks on ``repo``."""
    items: list[str] = []
    if (repo / "agent-practice-sprawl.toml").is_file():
        res = run(["agent-practice-sprawl", "check", "--no-update"], repo)
        match = _SPRAWL_FAIL_RE.search(res.stdout + "\n" + res.stderr)
        if match and int(match.group(1)) > 0:
            items.append(
                f"{repo.name}: sprawl {match.group(1)} fail, {match.group(2)} warn"
            )
    if (repo / "agent-practice-docs.toml").is_file():
        res = run(["agent-practice-docs", "check", "--strict"], repo)
        if res.returncode != 0:
            items.append(f"{repo.name}: agent-practice-docs check failed")
    return items


def scan_nightly_review(review_dir: Path) -> list[str]:
    """Return a finding if the latest nightly knowledge review flagged CHECK/REVERT."""
    if not review_dir.is_dir():
        return []
    reports = sorted(
        p for p in review_dir.glob("*.md") if not p.name.endswith(".prompt.md")
    )
    if not reports:
        return []
    latest = reports[-1]
    first = latest.read_text(encoding="utf-8").splitlines()[:1]
    line = first[0].strip() if first else ""
    if "CHECK" in line or "REVERT" in line:
        return [f"knowledge-nightly-review ({latest.name}): {line}"]
    return []
