"""Event, repo, ledger, and nightly-review scan helpers for ``agent_ops.garden``."""

from __future__ import annotations

import collections
import re
from math import inf
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import runs, sprawl_approvals
from agent_ops.commands import CommandResult, make_runner
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from agent_ops.garden_host import ExecFn
    from agent_ops.jsontypes import JsonObject

_SPRAWL_FAIL_RE = re.compile(r"(\d+)\s+fail,\s+(\d+)\s+warn")
_ALERT_KINDS = frozenset(
    {"tick-spawn-failed", "hook-error", "config-error", "merge-interrupted"}
)
_LEDGER_KINDS = frozenset({"stall", "blocked", "merge-failed", "collision"})
_LEDGER_RECOVERY = frozenset(
    {"claim", "takeover", "release", "progress", "unblock", "merged"}
)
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


def _jsonl_objects(path: Path) -> Iterator[JsonObject]:
    if path.is_file():
        yield from filter(
            None, map(loads_object, path.read_text(encoding="utf-8").splitlines())
        )


def scan_events(events_path: Path, cutoff: float) -> list[str]:
    """Count alert-worthy event kinds in ``events_path`` since ``cutoff``."""
    counts: collections.Counter[str] = collections.Counter()
    for obj in _jsonl_objects(events_path):
        ts = obj.get("ts")
        if isinstance(ts, (int, float)) and float(ts) < cutoff:
            continue
        kind = obj.get("kind")
        if isinstance(kind, str) and kind in _ALERT_KINDS:
            counts[kind] += 1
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


def _ledger_subject(entry: JsonObject, kind: str) -> tuple[str, ...]:
    if kind == "collision":
        return ("collision", str(entry.get("branch")), str(entry.get("other")))
    for field in ("unit", "session"):
        value = entry.get(field)
        if isinstance(value, str):
            return (field, value)
    return ()


def _ledger_counts(path: Path, now: float, cutoff: float) -> collections.Counter[str]:
    counts: collections.Counter[str] = collections.Counter()
    active: dict[tuple[str, ...], set[str]] = {}
    for entry in _jsonl_objects(path):
        stamp, kind = entry.get("time"), entry.get("kind")
        if (
            isinstance(stamp, bool)
            or not isinstance(stamp, (int, float))
            or not -inf < stamp <= now
            or not isinstance(kind, str)
        ):
            continue
        kind = "blocked" if kind == "block" else kind
        subject = _ledger_subject(entry, kind)
        if kind in _LEDGER_RECOVERY or (
            kind == "collision" and entry.get("paths") == []
        ):
            _ = active.pop(subject, None)
        elif kind in _LEDGER_KINDS:
            incidents = active.setdefault(subject, set())
            if kind not in incidents and stamp >= cutoff:
                counts[kind] += 1
            incidents.add(kind)
    return counts


def scan_ledgers(now: float, cutoff: float) -> list[str]:
    """Summarize incident transitions in recent runs' shared Git ledgers."""
    items: list[str] = []
    git = make_runner("git", seconds=45.0)
    for run in _recent_runs(now):
        if not run.units_repo:
            continue
        result = git(
            [
                "-C",
                run.units_repo,
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            ]
        )
        common = result.stdout.strip()
        if result.returncode != 0 or not common:
            continue
        ledger = Path(common) / "agent-ops" / run.id / "ledger.jsonl"
        counts = _ledger_counts(ledger, now, cutoff)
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
