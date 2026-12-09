"""Read-only trace, Sprawl, docs, and nightly-review digest for ``agent-runs garden``."""

from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs import adhoc, paths
from agent_runs.garden_host import (
    ExecFn,
    notify_oversee,
    scan_herdr_agents,
    scan_systemd_failed,
)
from agent_runs.garden_scan import (
    default_exec,
    default_repos,
    scan_events,
    scan_ledgers,
    scan_nightly_review,
    scan_repo,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

_SINCE_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhd])$", re.IGNORECASE)
_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


@dataclass(frozen=True)
class GardenOptions:
    """Options controlling one read-only ``agent-runs garden`` pass."""

    since: str = "24h"
    repos: tuple[Path, ...] = ()
    output: Path | None = None
    notify: bool = False
    wake: bool = False


@dataclass(frozen=True)
class GardenDigest:
    """Aggregated findings and rendered Markdown report for one garden run."""

    findings: tuple[str, ...]
    report_path: Path
    markdown: str
    notified: bool = False


def configure_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-runs garden`` flags on ``cmd``."""
    _ = cmd.add_argument(
        "--since", default="24h", help="lookback window for events.jsonl (default 24h)"
    )
    _ = cmd.add_argument("--repos", nargs="*", default=None, help="repos to audit")
    _ = cmd.add_argument("--output", default=None, help="Markdown digest path")
    _ = cmd.add_argument(
        "--notify", action="store_true", help="alert oversee-runs via WalkyTalky"
    )
    _ = cmd.add_argument(
        "--wake",
        action="store_true",
        help="with --notify: ensure oversee-runs is live and type the alert (--wake)",
    )


def _cutoff(since: str, now: float) -> float:
    match = _SINCE_RE.match(since.strip())
    if not match:
        raise ValueError(f"invalid --since duration {since!r}; use e.g. 24h or 7d")
    return now - float(match.group(1)) * _UNITS[match.group(2).lower()]


def run_garden(
    opts: GardenOptions | None = None,
    *,
    now: float | None = None,
    events_path: Path | None = None,
    nightly_dir: Path | None = None,
    exec_fn: ExecFn = default_exec,
) -> GardenDigest:
    """Execute one read-only gardening sweep and write its Markdown digest."""
    cfg = GardenOptions() if opts is None else opts
    moment = time.time() if now is None else now
    cutoff = _cutoff(cfg.since, moment)
    findings: list[str] = []
    findings.extend(scan_events(events_path or paths.events_file(), cutoff))
    findings.extend(scan_ledgers(moment, cutoff))
    for repo in cfg.repos or default_repos(moment):
        findings.extend(scan_repo(repo, exec_fn))
    findings.extend(scan_herdr_agents(exec_fn))
    findings.extend(scan_systemd_failed(exec_fn))
    findings.extend(adhoc.scan_adhoc(cutoff, cfg.repos or None))
    review_dir = (
        nightly_dir
        if nightly_dir is not None
        else Path.home() / ".local/state/knowledge-review/nightly"
    )
    findings.extend(scan_nightly_review(review_dir))

    day = datetime.fromtimestamp(moment, tz=UTC).strftime("%Y-%m-%d")
    report_path = cfg.output or (paths.state_dir() / "garden" / f"{day}.md")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    header = f"# Agent garden digest ({day}, window {cfg.since})\n\n"
    body = (
        "No actionable findings.\n"
        if not findings
        else "\n".join(f"- {item}" for item in findings) + "\n"
    )
    markdown = header + body
    _ = report_path.write_text(markdown, encoding="utf-8")

    notified = False
    if cfg.notify and findings:
        alert = (
            f"Garden digest ({len(findings)} items) at {report_path} — "
            "run triage-alerts (read-only) to prepare the Morning Brief: "
            + "; ".join(findings[:3])
        )
        notified = notify_oversee(alert, exec_fn, wake=cfg.wake)
    return GardenDigest(tuple(findings), report_path, markdown, notified)


def cmd_garden(
    since: str,
    repos: Sequence[str] | None,
    output: str | None,
    *,
    notify: bool = False,
    wake: bool = False,
) -> int:
    """CLI entry point for ``agent-runs garden``."""
    try:
        res = run_garden(
            GardenOptions(
                since=since,
                repos=tuple(Path(p) for p in (repos or ())),
                output=Path(output) if output else None,
                notify=notify,
                wake=wake,
            )
        )
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-runs: {exc}\n")
        return 2
    _ = sys.stdout.write(
        f"garden: {len(res.findings)} finding(s) written to {res.report_path}"
        + (" (notified oversee-runs)" if res.notified else "")
        + "\n"
    )
    for item in res.findings:
        _ = sys.stdout.write(f"  - {item}\n")
    return 0
