"""Read-only 7d path-churn detector (git reverts, ledger and merge conflicts)."""

from __future__ import annotations

import collections
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import garden_loop_health_io as io

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

DEFAULT_MIN_PATH_HITS = 2
_CONFLICT_KINDS = frozenset({"collision", "merge-failed"})


@dataclass(frozen=True)
class PathChurnFinding:
    """One file path with repeated reversals or conflicts over the window."""

    repo: str
    path: str
    reversals: int
    conflicts: int

    @property
    def total(self) -> int:
        return self.reversals + self.conflicts


def _run_git(repo: Path, args: Sequence[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


_REVERT_SUBJECT = re.compile(r"revert\b", re.IGNORECASE)


def _git_reverts(repo: Path, cutoff: float, moment: float) -> collections.Counter[str]:
    args = ("log", f"--since=@{int(cutoff)}", f"--until=@{int(moment)}")
    more = ("--name-only", "--pretty=format:%x00%s")
    counts: collections.Counter[str] = collections.Counter()
    for block in _run_git(repo, (*args, *more)).split("\0")[1:]:
        subject, _, names = block.partition("\n")
        if _REVERT_SUBJECT.match(subject):
            counts.update(ln.strip() for ln in names.splitlines() if ln.strip())
    return counts


def _entry_paths(
    entry: Mapping[str, object], cutoff: float, moment: float
) -> list[str]:
    ts = io.num(entry.get("time"))
    if ts is None or not cutoff <= ts <= moment:
        return []
    if entry.get("kind") not in _CONFLICT_KINDS:
        return []
    out: list[str] = []
    for key in ("paths", "conflict_files"):
        if io.is_seq(raw := entry.get(key)):
            out.extend(p.strip() for p in raw if isinstance(p, str) and p.strip())
    return out


def _ledger_conflicts(
    repo: Path, cutoff: float, moment: float
) -> collections.Counter[str]:
    common = _run_git(
        repo, ("rev-parse", "--path-format=absolute", "--git-common-dir")
    ).strip()
    ops_dir = Path(common) / "agent-ops" if common else None
    if ops_dir is None or not ops_dir.is_dir():
        return collections.Counter()
    return collections.Counter(
        rel
        for ledger in sorted(ops_dir.glob("*/ledger.jsonl"))
        for entry in io.iter_jsonl(ledger)
        for rel in _entry_paths(entry, cutoff, moment)
    )


def _worktree_conflicts(
    root: Path, cutoff: float, moment: float
) -> dict[Path, collections.Counter[str]]:
    by_repo: dict[Path, collections.Counter[str]] = {}
    for row in io.load_json_array(root / "dispatch-worktrees.json"):
        ts = io.num(row.get("created_at"))
        repo_raw, files = row.get("repo"), row.get("conflict_files")
        if ts is None or not cutoff <= ts <= moment:
            continue
        if not isinstance(repo_raw, str) or not io.is_seq(files):
            continue
        bucket = by_repo.setdefault(Path(repo_raw).resolve(), collections.Counter())
        bucket.update(p.strip() for p in files if isinstance(p, str) and p.strip())
    return by_repo


def detect_path_churn(
    repos: Sequence[Path],
    *,
    state_dir: Path | None = None,
    now: float | None = None,
    window_days: int = io.DEFAULT_WINDOW_DAYS,
    min_hits: int = DEFAULT_MIN_PATH_HITS,
) -> tuple[PathChurnFinding, ...]:
    """Find file paths with repeated reverts or merge/ledger conflicts."""
    moment = time.time() if now is None else now
    cutoff = moment - window_days * 86400.0
    wt_map = _worktree_conflicts(io.resolve_state_dir(state_dir), cutoff, moment)
    findings: list[PathChurnFinding] = []
    for repo in repos:
        revs = _git_reverts(repo, cutoff, moment)
        confs = _ledger_conflicts(repo, cutoff, moment)
        confs.update(wt_map.get(repo.resolve(), collections.Counter()))
        findings.extend(
            PathChurnFinding(repo.name, rel, revs[rel], confs[rel])
            for rel in sorted(set(revs) | set(confs))
            if revs[rel] + confs[rel] >= min_hits
        )
    findings.sort(key=lambda f: (-f.total, -f.reversals, -f.conflicts, f.repo, f.path))
    return tuple(findings)
