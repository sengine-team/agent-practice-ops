"""Host and communication health detectors for ``agent_ops.garden``."""

from __future__ import annotations

import os
import re
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    division_ready_stall,
    divisions,
    garden_host,
    garden_obsolete,
    garden_providers,
    garden_report,
    interactive,
    paths,
    wake,
)
from agent_ops.dispatch_worktree import scan_conflicts
from agent_ops.garden_inbox import closed_worker_owners, pointer_finding, scan_inboxes
from agent_ops.garden_repos import repo_inbox_owners
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.garden_host import ExecFn
    from agent_ops.garden_scan import GardenScope

    type _Divs = Mapping[str, divisions.Division]

_REPO_RE = re.compile(r"\(repo:\s*([^)]+)\)")
_BRACKET_RE = re.compile(r"\[([^\]]+)\]")
_ADHOC_RE = re.compile(r"^adhoc \(([^)]+)\):")
_CONFLICT_RE = re.compile(r"^dispatch-worktree:\s+conflict in ([^(]+)\(")
_SYS_PREFIXES = frozenset(
    {
        "events",
        "ledger",
        "herdr",
        "comms",
        "providers",
        "skills",
        "handoff",
        "systemd",
        "usage",
        "knowledge-nightly-review",
        "conflict",
        "stale",
    }
)


def scan_comms(
    state_dir: Path, divs: _Divs, *, now: float, herdr: Runner | None = None
) -> list[str]:
    """Flag stale pointers, unread notices for closed workers, and inbox backlogs."""
    root = state_dir / "handoffs"
    marks = sorted((root / "pointers").glob("*.pointer"))
    splits = {m.stem for m in marks if m.stem.startswith("agent:")}
    owed = [*marks, *(root / "pointers").glob("*.oversee-owed")]
    held = wake.paused_holds(root / "pointers", wake.paused_divisions())
    due = sorted(set(owed) - held)
    out = [f for m in due if (f := pointer_finding(m, divs, now))]
    obs = garden_obsolete.obsolete_receipts(state_dir)
    owners = repo_inbox_owners(divs) | closed_worker_owners(
        state_dir, _live_panes(herdr)
    )
    out.extend(scan_inboxes(state_dir, now, obs, splits, owners))
    found = [
        f"comms: split inbox [{q}] resolves to division {d.name}"
        for q in sorted(splits)
        if (d := divisions.find_desk(q.removeprefix("agent:"), divs))
    ]
    return [*out, *found]


def _match_repo_div(raw: str, loaded: _Divs) -> str | None:
    path, name = Path(raw), Path(raw).name
    for div in loaded.values():
        if any(r == path or r.name == name for r in div.repos):
            return div.name
    best = max(
        (
            (len(p), div.name)
            for div in loaded.values()
            for p in div.repo_prefixes
            if name.startswith(p)
        ),
        default=(0, ""),
    )
    return best[1] or None


def finding_owner(key: str, text: str, default_div: str, loaded: _Divs) -> str:
    """Resolve a finding's owning division, falling back to ``default_div``."""
    if (
        (hit := _REPO_RE.search(text))
        and (raw := hit.group(1).strip()).startswith("/")
        and (owner := _match_repo_div(raw, loaded))
    ):
        return owner
    if hit := _BRACKET_RE.search(text):
        tag = hit.group(1).split("|", 1)[0].strip().removeprefix("agent:")
        if d := divisions.find_desk(tag, loaded):
            return d.name
    head = (
        hit.group(1).strip()
        if (hit := _ADHOC_RE.match(key) or _CONFLICT_RE.match(key))
        else key.split(":", 1)[0].strip()
    )
    if head and head not in _SYS_PREFIXES and (owner := _match_repo_div(head, loaded)):
        return owner
    return default_div


def scan_nightly_review(review_dir: Path) -> list[str]:
    """Return a finding if the latest nightly knowledge review flagged CHECK/REVERT."""
    latest = max(
        (p for p in review_dir.glob("*.md") if not p.name.endswith(".prompt.md")),
        default=None,
    )
    if latest is None:
        return []
    line = next(iter(latest.read_text(encoding="utf-8").splitlines()), "").strip()
    if "CHECK" in line or "REVERT" in line:
        return [f"knowledge-nightly-review ({latest.name}): {line}"]
    return []


def scan_host(
    scope: GardenScope, exec_fn: ExecFn, *, clear_transients: bool = True
) -> list[str]:
    configured = os.environ.get("AGENT_OPS_NIGHTLY_REVIEW_DIR")
    fallback = paths.state_dir().parent / "knowledge-review/nightly"
    review_dir = Path(configured).expanduser() if configured else fallback

    def herdr(args: Sequence[str]) -> CommandResult:
        return exec_fn(["herdr", *args], None)

    return [
        *garden_host.scan_herdr_agents(exec_fn),
        *garden_host.scan_herdr_panes(exec_fn),
        *scan_comms(paths.state_dir(), scope.loaded, now=scope.now, herdr=herdr),
        *garden_providers.scan_providers(exec_fn),
        *interactive.scan_unfinished_handoffs(paths.state_dir()),
        *scan_conflicts(paths.state_dir()),
        *garden_host.scan_systemd_failed(exec_fn, clear_transients=clear_transients),
        *scan_nightly_review(scope.nightly_dir or review_dir),
    ]


def scan_handoffs(
    scope: GardenScope,
    by_div: dict[str, list[str]],
    exec_fn: ExecFn,
) -> list[str]:
    stalled: dict[str, list[str]] = {}
    root = paths.state_dir()
    for div, line in [
        *wake.stuck_handoff_findings(root, now=scope.now),
        *division_ready_stall.live_stall_findings(
            root, scope.loaded, scope.now, exec_fn
        ),
    ]:
        stalled.setdefault(div, []).append(line)
        by_div.setdefault(div, []).append(line)
    if scope.target is not None:
        return garden_report.scoped_findings(scope.target, stalled, scope.loaded)
    return list(chain.from_iterable(stalled.values()))


def _live_panes(run: Runner | None) -> set[str] | None:
    if run is None:
        return None
    reply = run(["pane", "list"])
    raw = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    rows = result.get("panes") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return None
    ids = {
        pane
        for row in rows
        if isinstance(row, JsonObject) and isinstance(pane := row.get("pane_id"), str)
    }
    return ids if len(ids - {""}) == len(rows) else None
