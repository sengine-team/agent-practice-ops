"""Markdown rendering and per-division digest writer for ``agent-ops garden``."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, divisions_match, sidecars
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping


@dataclass(frozen=True)
class GardenOptions:
    """Options controlling one read-only ``agent-ops garden`` pass."""

    since: str = "24h"
    repos: tuple[Path, ...] = ()
    division: str | None = None
    output: Path | None = None
    notify: bool = False
    wake: bool = False
    cache_hit_threshold: float | None = None


def options_from_args(args: argparse.Namespace) -> GardenOptions:
    """Build ``GardenOptions`` from parsed CLI arguments."""
    raw_repos: object = getattr(args, "repos", None)
    repos = (
        tuple(Path(p) for p in raw_repos if isinstance(p, str))
        if is_list(raw_repos)
        else ()
    )
    out_raw: object = getattr(args, "output", None)
    div_raw: object = getattr(args, "division", None)
    return GardenOptions(
        since=str(getattr(args, "since", None) or "24h"),
        repos=repos,
        division=div_raw if isinstance(div_raw, str) and div_raw else None,
        output=Path(out_raw) if isinstance(out_raw, str) and out_raw else None,
        notify=bool(getattr(args, "notify", False)),
        wake=bool(getattr(args, "wake", False)),
    )


def configure_garden_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops garden`` flags on ``cmd``."""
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
    _ = cmd.add_argument(
        "--wake",
        action="store_true",
        help="with --notify: ensure oversee is live and type the alert (--wake)",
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
        return None, explicit or fallback
    matched = divisions.find_division(div_query, loaded)
    if matched is None:
        raise ValueError(f"unknown division {div_query!r}")
    return matched, explicit or divisions_match.division_repos(matched, loaded)


def scan_grouped(
    target_repos: tuple[Path, ...],
    loaded: Mapping[str, divisions.Division],
    scan_one: Callable[[Path], list[str]],
) -> tuple[list[str], dict[str, list[str]]]:
    """Scan ``target_repos``, redirecting upstream repos to their sidecar repo."""
    configured_sidecars = sidecars.load_sidecars()
    owners_by_target: dict[Path, set[str]] = {}
    for repo in target_repos:
        sc = sidecars.resolve_sidecar(repo, configured_sidecars)
        target = sc.dir.resolve() if sc is not None else repo.resolve()
        if (target / ".git").exists():
            owner = divisions_match.resolve_division(repo, loaded).name
            owners_by_target.setdefault(target, set()).add(owner)

    all_found: list[str] = []
    by_div: dict[str, list[str]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = pool.map(scan_one, owners_by_target)
        for owners, found in zip(owners_by_target.values(), results, strict=True):
            all_found.extend(found)
            if found:
                for owner in sorted(owners):
                    by_div.setdefault(owner, []).extend(found)
    return all_found, by_div


def adhoc_targets(
    target_div: divisions.Division | None, target_repos: tuple[Path, ...]
) -> tuple[bool, tuple[Path, ...] | None]:
    """Return ``(should_scan, repos_arg)`` for ``adhoc.scan_adhoc``."""
    if target_div is not None and not target_repos:
        return False, None
    return True, target_repos or None


def brief_line(item: briefs.Brief) -> str:
    extra = f" [{item.repo}]" if item.repo else ""
    return (
        f"brief [{item.division} | {item.severity}]{extra} "
        f"{item.title}: {item.summary} ({item.id})"
    )


def _division_heading(name: str, loaded: Mapping[str, divisions.Division]) -> str:
    div = loaded.get(name)
    if div is None:
        return f"`{name}`"
    parent_note = f" (under `{div.parent}`)" if div.parent else ""
    return f"`{div.name}` (`{div.tag}:ovr`){parent_note}"


def render_markdown(
    day: str,
    since: str,
    open_briefs: list[briefs.Brief],
    system_findings: list[str],
    loaded: Mapping[str, divisions.Division],
) -> str:
    lines = [f"# Agent garden digest ({day}, window {since})", ""]
    if not open_briefs and not system_findings:
        lines.append("No actionable findings.")
        return "\n".join(lines) + "\n"
    if open_briefs:
        lines.extend(["## Division briefs", ""])
        by_div: dict[str, list[briefs.Brief]] = {}
        for item in open_briefs:
            by_div.setdefault(item.division, []).append(item)
        for div_name in sorted(by_div):
            lines.append(f"### {_division_heading(div_name, loaded)}")
            lines.extend(
                f"- [{item.severity}] **{item.title}** ({item.id}): {item.summary}"
                for item in by_div[div_name]
            )
            lines.append("")
    if system_findings:
        lines.extend(["## System & repo findings", ""])
        lines.extend(f"- {finding}" for finding in system_findings)
        lines.append("")
    return "\n".join(lines)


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
