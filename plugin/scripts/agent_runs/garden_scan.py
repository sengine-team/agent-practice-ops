"""Event, repo, nightly-review, and WalkyTalky scan helpers for ``agent_runs.garden``."""

from __future__ import annotations

import collections
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs.commands import CommandResult, make_runner
from agent_runs.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_SPRAWL_FAIL_RE = re.compile(r"(\d+)\s+fail,\s+(\d+)\s+warn")
_ALERT_KINDS = ("tick-spawn-failed", "hook-error", "config-error", "merge-interrupted")

type ExecFn = Callable[[Sequence[str], Path | None], CommandResult]


def default_exec(argv: Sequence[str], cwd: Path | None) -> CommandResult:
    """Invoke a subprocess command, passing repo-root flags for Sprawl and Docs."""
    program = argv[0]
    args = list(argv[1:])
    if cwd is not None and program == "agent-practice-sprawl":
        args = [*args, "--root", str(cwd)]
    elif cwd is not None and program == "agent-practice-docs":
        args = [*args, "--repo-root", str(cwd)]
    return make_runner(program, seconds=45.0)(args)


def scan_events(events_path: Path, cutoff: float) -> list[str]:
    """Count alert-worthy event kinds in ``events_path`` since ``cutoff``."""
    if not events_path.is_file():
        return []
    counts: collections.Counter[str] = collections.Counter()
    for line in events_path.read_text(encoding="utf-8").splitlines():
        obj = loads_object(line)
        if obj is None:
            continue
        ts = obj.get("ts")
        if isinstance(ts, (int, float)) and float(ts) < cutoff:
            continue
        kind = obj.get("kind")
        if isinstance(kind, str) and kind in _ALERT_KINDS:
            counts[kind] += 1
    return [f"events: {kind} x{count}" for kind, count in counts.most_common()]


def default_repos() -> tuple[Path, ...]:
    """Return all ``agent-practice-*`` git repos under ``/mnt/work/projects``."""
    base = Path("/mnt/work/projects")
    if not base.is_dir():
        return ()
    return tuple(
        sorted(p for p in base.glob("agent-practice-*") if (p / ".git").exists())
    )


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


def notify_oversee(summary: str, run: ExecFn) -> bool:
    """Send one WalkyTalky alert to the live ``oversee-runs`` session."""
    who = run(["collie", "walky", "who", "--json"], None)
    if who.returncode != 0:
        return False
    parsed = loads_object(who.stdout)
    entries = parsed.get("entries") if parsed is not None else None
    if not is_list(entries):
        return False
    addr = ""
    for item in entries:
        if isinstance(item, JsonObject) and item.get("agent_name") == "oversee-runs":
            raw_addr = item.get("address")
            if isinstance(raw_addr, str) and raw_addr:
                addr = raw_addr
                break
    if not addr:
        return False
    sent = run(
        ["collie", "walky", "send", addr, "--subject", "garden-digest", summary], None
    )
    return sent.returncode == 0
