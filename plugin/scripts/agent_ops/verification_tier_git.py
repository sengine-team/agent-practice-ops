"""Git helpers and diff parsing for tiered verification."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass(frozen=True)
class DiffEntry:
    path: str
    old_mode: str
    new_mode: str
    status: str
    added: int
    deleted: int
    binary: bool


@dataclass(frozen=True)
class RepoRefs:
    repo: Path
    base: str
    candidate: str
    target: str


def run_git(repo: Path, args: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def show_file(repo: Path, commit: str, rel: str) -> str | None:
    res = run_git(repo, ("show", f"{commit}:{rel}"))
    return res.stdout if res.returncode == 0 else None


def resolve_refs(repo: Path, base: str, candidate: str, target: str | None) -> RepoRefs:
    base_sha = _rev(repo, base)
    cand_sha = _rev(repo, candidate)
    tgt_sha = _rev(repo, target) if target else base_sha
    for tip in (cand_sha, tgt_sha):
        if (
            run_git(repo, ("merge-base", "--is-ancestor", base_sha, tip)).returncode
            != 0
        ):
            raise ValueError(f"base {base_sha[:12]} is not an ancestor of {tip[:12]}")
    return RepoRefs(repo, base_sha, cand_sha, tgt_sha)


def _rev(repo: Path, ref: str) -> str:
    res = run_git(repo, ("rev-parse", "--verify", f"{ref}^{{commit}}"))
    if res.returncode != 0:
        raise ValueError(f"cannot resolve commit {ref!r}: {res.stderr.strip()}")
    return res.stdout.strip()


def _parse_numstat(stdout: str) -> dict[str, tuple[int, int, bool]]:
    stats: dict[str, tuple[int, int, bool]] = {}
    for token in stdout.split("\0"):
        parts = token.split("\t", 2)
        if len(parts) != 3:
            continue
        added_s, deleted_s, path = parts
        if added_s == "-" or deleted_s == "-":
            stats[path] = (0, 0, True)
        else:
            stats[path] = (int(added_s), int(deleted_s), False)
    return stats


def diff_entries(repo: Path, base: str, candidate: str) -> list[DiffEntry]:
    raw_res = run_git(repo, ("diff", "--raw", "--no-renames", "-z", base, candidate))
    num_res = run_git(
        repo, ("diff", "--numstat", "--no-renames", "-z", base, candidate)
    )
    if raw_res.returncode != 0 or num_res.returncode != 0:
        raise ValueError("git diff failed")
    stats = _parse_numstat(num_res.stdout)
    tokens = [t for t in raw_res.stdout.split("\0") if t]
    entries: list[DiffEntry] = []
    for idx in range(0, len(tokens) - 1, 2):
        fields = tokens[idx].lstrip(":").split()
        if len(fields) < 5:
            continue
        path = tokens[idx + 1]
        added, deleted, binary = stats.get(path, (0, 0, False))
        entries.append(
            DiffEntry(path, fields[0], fields[1], fields[4], added, deleted, binary)
        )
    return entries


def changed_base_lines(refs: RepoRefs, path: str) -> list[tuple[int, int]]:
    diff = run_git(
        refs.repo,
        ("diff", "-U0", "--no-renames", refs.base, refs.candidate, "--", path),
    ).stdout
    spans: list[tuple[int, int]] = []
    for line in diff.splitlines():
        m = _HUNK_RE.match(line)
        if m:
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            spans.append((start, start + max(count - 1, 0)))
    return spans
