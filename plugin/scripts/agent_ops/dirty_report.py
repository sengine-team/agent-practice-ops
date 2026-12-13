"""Shared read-only dirty-cwd inspection and division-routed reporting."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_dirty_git as dirty_git
from agent_ops import clean_idle, clean_idle_store, divisions, garden_report, wake

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops import clean_sweep

DIRTY_BRIEF_PREFIX = "Dirty worker panes closed"
HANDOFF_TITLE = "Garden: dirty checkouts"
DirtySnapshot = dirty_git.DirtySnapshot
dirty_cwd_snapshot = dirty_git.dirty_cwd_snapshot
_CWD_FIELD_RE = re.compile(r"\| cwd: ([^|\n]+?) \|")
_field = clean_idle_store.field
type DirtyEntry = tuple[DirtySnapshot, str, list[str]]


def receipt_id(division: str, cwds: Sequence[str]) -> str:
    """Build a stable ``clean-dirty-<division>-<cwd-hash>`` receipt ID."""
    safe = division.replace("/", "_").strip() or divisions.OVERSEE_DIVISION
    digest = hashlib.sha256("\n".join(sorted(cwds)).encode("utf-8")).hexdigest()[:12]
    return f"clean-dirty-{safe}-{digest}"


def _open_dirty_cwds(state_dir: Path) -> set[str]:
    return {
        m.group(1).strip()
        for b in garden_report.briefs.list_briefs(state_dir=state_dir)
        if b.severity == "blocker" and b.title.startswith(DIRTY_BRIEF_PREFIX)
        for m in _CWD_FIELD_RE.finditer(b.summary)
    }


def _pane_division(
    repo: Path, ws: str, rec_div: str, loaded: Mapping[str, divisions.Division]
) -> str:
    if rec_div:
        found = divisions.find_division(rec_div, loaded)
        return found.name if found is not None else rec_div
    resolved = garden_report.divisions_match.resolve_division(repo, loaded)
    if not resolved.standalone:
        return resolved.name
    tag = ws.removesuffix(":ao") if ws.endswith(":ao") else ""
    found = divisions.find_division(tag, loaded) if tag else None
    return found.name if found is not None else divisions.OVERSEE_DIVISION


def _in_worktree(cwd: str, wt: str) -> bool:
    return bool(wt and cwd and Path(cwd).resolve().is_relative_to(Path(wt).resolve()))


def _pane_snaps(sweep: clean_sweep.Sweep) -> list[tuple[str, str, str, DirtySnapshot]]:
    env, out = sweep.env, list[tuple[str, str, str, DirtySnapshot]]()
    for row, agent, _, _ in sweep.acc.pending:
        rec = clean_idle.dispatch_record_for_pane(env.idle_ctx, row, agent)
        pid = _field(row, "pane_id")
        ws = env.worker_ws.get(_field(row, "workspace_id"), "")
        wt = rec.worktree if rec and rec.worktree else ""
        cwds = dict.fromkeys(
            (*clean_idle.pane_cwds(row, agent), *((wt,) if wt else ()))
        )
        for cwd in cwds:
            rdiv, rrepo = (
                (rec.division, rec.repo) if rec and _in_worktree(cwd, wt) else ("", "")
            )
            if snap := dirty_cwd_snapshot(env.hold.git, cwd, rrepo):
                out.append((pid, ws, rdiv, snap))
    return out


def _collect_dirty(sweep: clean_sweep.Sweep, state_dir: Path) -> list[DirtyEntry]:
    if not (snaps := _pane_snaps(sweep)):
        return []
    seen, loaded = _open_dirty_cwds(state_dir), divisions.load_divisions()
    by_cwd: dict[str, DirtyEntry] = {}
    for pid, ws, rdiv, snap in snaps:
        if snap.cwd not in seen:
            div = _pane_division(Path(snap.repo), ws, rdiv, loaded)
            pids = by_cwd.setdefault(snap.cwd, (snap, div, []))[2]
            if pid not in pids:
                pids.append(pid)
    return list(by_cwd.values())


def _format_entry(s: DirtySnapshot, div: str, pids: Sequence[str]) -> str:
    st = "    " + s.status_short.replace("\n", "\n    ")
    df = "    " + s.diffstat.replace("\n", "\n    ")
    return f"- panes: {', '.join(pids)} | division: {div} | repo: {s.repo} | cwd: {s.cwd} | branch: {s.branch}\n  status:\n{st}\n  diffstat:\n{df}"


def file_division_reports(
    entries: Sequence[DirtyEntry], *, state_dir: Path, moment: float
) -> tuple[list[str], list[str], frozenset[str]]:
    """File one deduped handoff and matching blocker brief per division."""
    seen = _open_dirty_cwds(state_dir)
    by_div: dict[str, list[DirtyEntry]] = {}
    for entry in entries:
        if entry[0].cwd not in seen:
            by_div.setdefault(entry[1], []).append(entry)
    lines, errors, blocked = list[str](), list[str](), set[str]()
    br, hf, sd = garden_report.briefs, wake.handoffs, state_dir
    for div, group in by_div.items():
        body = "\n".join(_format_entry(s, div, p) for s, _, p in group)
        repos = {s.repo for s, _, _ in group}
        repo = next(iter(repos)) if len(repos) == 1 else ""
        rcpt = receipt_id(div, [s.cwd for s, _, _ in group])
        msg = f"agent-ops clean closed dirty worker pane(s). Dispatch a --mode garden worker to commit, integrate, or discard; files left untouched on disk:\n{body}"
        h_in = hf.HandoffInput(div, HANDOFF_TITLE, msg, repo=repo)
        try:
            for key in (rcpt, f"{rcpt}-{int(moment)}", ""):
                q = hf.add_handoff(h_in, now=moment, receipt=key, state_dir=sd)
                if q.done is None:
                    break
            title = f"{DIRTY_BRIEF_PREFIX} ({len(group)} cwd(s))"
            b_in = br.BriefInput(div, title, body, "blocker", repo=repo)
            brief = br.add_brief(b_in, now=moment, state_dir=sd, reuse_open=True)
        except (ValueError, OSError) as exc:
            errors.append(f"dirty-pane report failed ({div}): {exc}")
            blocked.update(pid for _, _, pids in group for pid in pids)
            continue
        lines.append(
            f"reported {len(group)} dirty cwd(s) to {div} ({brief.id}, {q.id})"
        )
    return lines, errors, frozenset(blocked)


def report_dirty_pending(sweep: clean_sweep.Sweep, state_dir: Path) -> frozenset[str]:
    """Preview or file per-division dirty-cwd reports before closing panes."""
    if not (entries := _collect_dirty(sweep, state_dir)):
        return frozenset()
    if sweep.opts.dry_run:
        sweep.acc.dirty_lines.extend(
            f"would report dirty cwd {s.cwd} -> {d} (panes: {', '.join(p)}, branch: {s.branch})"
            for s, d, p in entries
        )
        return frozenset()
    ls, errs, blk = file_division_reports(
        entries, state_dir=state_dir, moment=sweep.env.moment
    )
    sweep.acc.dirty_lines.extend(ls)
    sweep.acc.errors.extend(errs)
    return blk
