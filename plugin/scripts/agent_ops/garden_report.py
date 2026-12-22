"""Markdown rendering and per-division digest writer for ``agent-ops garden``."""

from __future__ import annotations

import re
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agent_ops import (
    brief_list_view,
    briefs,
    divisions,
    divisions_match,
    garden_closed,
    list_format,
    sidecars,
)
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Iterator, Mapping


@dataclass(frozen=True)
class GardenOptions:
    since: str = "24h"
    repos: tuple[Path, ...] = ()
    division: str | None = None
    output: Path | None = None
    notify: bool = False
    wake: bool = False
    cache_hit_threshold: float | None = None
    dry_run: bool = False
    prune: bool = False
    retention_days: float = 3.0
    apply: bool = False
    host_sessions: bool = False
    archive_scan: bool = False


def options_from_args(args: argparse.Namespace) -> GardenOptions:
    raw_repos: object = getattr(args, "repos", None)
    repos = (
        tuple(Path(p) for p in raw_repos if isinstance(p, str))
        if is_list(raw_repos)
        else ()
    )
    out_raw: object = getattr(args, "output", None)
    div_raw: object = getattr(args, "division", None)
    raw_days: object = getattr(args, "retention_days", None)
    retention = (
        float(raw_days)
        if isinstance(raw_days, (int, float)) and not isinstance(raw_days, bool)
        else 3.0
    )
    return GardenOptions(
        since=str(getattr(args, "since", None) or "24h"),
        repos=repos,
        division=div_raw if isinstance(div_raw, str) and div_raw else None,
        output=Path(out_raw) if isinstance(out_raw, str) and out_raw else None,
        notify=bool(getattr(args, "notify", False)),
        wake=bool(getattr(args, "wake", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
        prune=bool(getattr(args, "prune", False)),
        retention_days=retention,
        apply=bool(getattr(args, "apply", False)),
        archive_scan=bool(getattr(args, "archive_scan", False)),
        host_sessions=bool(getattr(args, "host_sessions", False)),
    )


def configure_garden_parser(cmd: argparse.ArgumentParser) -> None:
    _ = cmd.add_argument(
        "--since", default="24h", help="lookback window for events.jsonl (default 24h)"
    )
    _ = cmd.add_argument("--repos", nargs="*", default=None, help="repos to audit")
    _ = cmd.add_argument(
        "--division", default=None, help="scope digest to one division (name or short)"
    )
    _ = cmd.add_argument("--output", default=None, help="Markdown digest path")
    _ = cmd.add_argument(
        "--notify", action="store_true", help="alert oversee via WalkyTalky"
    )
    _ = cmd.add_argument("--wake", action="store_true", help="wake oversee on --notify")
    _ = cmd.add_argument(
        "--dry-run", action="store_true", help="preview without writes"
    )
    _ = cmd.add_argument(
        "--archive-scan",
        action="store_true",
        help="Inventory local archived work without fetching or removing refs",
    )
    _ = cmd.add_argument("--prune", action="store_true", help="archive aged records")
    _ = cmd.add_argument(
        "--retention-days", type=float, default=3.0, help="archive retention days (3)"
    )


_SINCE_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhd])$", re.IGNORECASE)
_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def cutoff_time(since: str, now: float) -> float:
    """Return epoch timestamp ``since`` before ``now`` (e.g. ``24h`` or ``7d``)."""
    match = _SINCE_RE.match(since.strip())
    if not match:
        raise ValueError(f"invalid --since duration {since!r}; use e.g. 24h or 7d")
    return now - float(match.group(1)) * _UNITS[match.group(2).lower()]


def scope_repos(
    div_query: str | None,
    loaded: Mapping[str, divisions.Division],
    explicit: tuple[Path, ...],
    fallback: tuple[Path, ...],
) -> tuple[divisions.Division | None, tuple[Path, ...]]:
    """Resolve target division (if any) and the repos to scan."""
    if not div_query:
        return None, explicit or tuple(
            sorted(set(fallback).union(divisions_match.division_repos(None, loaded)))
        )
    matched = divisions.find_division(div_query, loaded)
    if matched is None:
        raise ValueError(f"unknown division {div_query!r}")
    return matched, explicit or divisions_match.division_repos(matched, loaded)


def recurrence_exclusions() -> set[Path]:
    source = divisions.config_path()
    try:
        data = tomllib.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    garden: object = data.get("garden", {})
    if not isinstance(garden, dict):
        msg = "garden must be a table"
        raise ValueError(msg)
    raw = cast("dict[str, object]", garden).get("recurrence_excluded_paths", [])
    if not is_list(raw):
        msg = "garden.recurrence_excluded_paths must be an array of absolute paths"
        raise ValueError(msg)
    excluded: set[Path] = set()
    for item in raw:
        if not isinstance(item, str) or "\x00" in item or not Path(item).is_absolute():
            msg = "garden.recurrence_excluded_paths must contain only absolute paths"
            raise ValueError(msg)
        excluded.add(Path(item))
    return excluded


def is_upstream(repo: Path) -> bool:
    """An upstream clone has a sidecar entry; garden does not mine its history."""
    return sidecars.resolve_sidecar(repo) is not None


def scan_grouped[T](
    target_repos: tuple[Path, ...],
    loaded: Mapping[str, divisions.Division],
    scan_one: Callable[[Path], T],
) -> Iterator[tuple[Path, set[str], str, T]]:
    """Yield results, digest recipients, and the configured intake owner."""
    configured = sidecars.load_sidecars()
    sources = {s.dir.resolve(): s.repo for s in reversed(configured.values())}
    owners_by_target: dict[Path, set[str]] = {}
    for repo in target_repos:
        sc = sidecars.resolve_sidecar(repo, configured)
        target = sc.dir.resolve() if sc is not None else repo.resolve()
        if (target / ".git").exists():
            owner = divisions_match.resolve_division(repo, loaded).name
            owners_by_target.setdefault(target, set()).add(owner)

    with ThreadPoolExecutor(max_workers=4) as pool:
        scans = {repo: pool.submit(scan_one, repo) for repo in owners_by_target}
        for repo, scan in scans.items():
            owner = divisions_match.resolve_division(sources.get(repo, repo), loaded)
            yield repo, owners_by_target[repo], owner.name, scan.result()


def adhoc_targets(
    target_div: divisions.Division | None, target_repos: tuple[Path, ...]
) -> tuple[bool, tuple[Path, ...] | None]:
    """Return ``(should_scan, repos_arg)`` for ``adhoc.scan_adhoc``."""
    if target_div is not None and not target_repos:
        return False, None
    return True, target_repos or None


actionable_briefs = brief_list_view.actionable_briefs


render_markdown = garden_closed.render_markdown


def brief_line(item: briefs.Brief) -> str:
    extra = f" [{item.repo}]" if item.repo else ""
    summary = list_format.preview_text(item.summary)
    return (
        f"brief [{item.division} | {item.severity}]{extra} "
        f"{item.title}: {summary} ({item.id})"
    )


def division_scope(
    target_div: divisions.Division | None, loaded: Mapping[str, divisions.Division]
) -> frozenset[str] | None:
    """Return the set of division names in scope, or None for all divisions."""
    if target_div is None:
        return None
    return frozenset(divisions_match.descendant_names(target_div.name, loaded))


def write_digests(
    day: str,
    since: str,
    open_briefs: list[briefs.Brief],
    division_findings: Mapping[str, list[str]],
    loaded: Mapping[str, divisions.Division],
) -> None:
    """Write per-division deterministic digests under ``garden/divisions/``."""
    out_dir = divisions.state_path() / "garden" / "divisions"
    for div in loaded.values():
        scope = set(divisions_match.descendant_names(div.name, loaded))
        div_briefs = [b for b in open_briefs if b.division in scope]
        div_findings = scoped_findings(div, division_findings, loaded)
        md = render_markdown(day, since, div_briefs, div_findings, loaded)
        divisions.atomic_write(out_dir / f"{div.name}.md", md)


def scoped_findings(
    div: divisions.Division,
    findings: Mapping[str, list[str]],
    loaded: Mapping[str, divisions.Division],
) -> list[str]:
    """Collect findings for one division and its descendants."""
    scope = divisions_match.descendant_names(div.name, loaded)
    return [line for name in sorted(scope) for line in findings.get(name, ())]
