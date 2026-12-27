"""Deterministic doc-drift detection for ``agent_ops.garden``."""

from __future__ import annotations

import re
import time
from itertools import takewhile
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import jsontypes
from agent_ops.commands import TIMED_OUT
from agent_ops.jsontypes import JsonObject as Obj

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_host import ExecFn

_DOC_WINDOW_S = 7 * 86400.0
_DRIFT_DOC_TYPES = (
    "stale",
    "stale_report_only",
    "contradiction",
    "legacy_unverified",
    "dangling",
)
_DOC_BASENAMES = frozenset(
    {"agents.md", "readme.md", "manual.md", "changelog.md", "skill.md"}
)
_NON_REF_DOC_DIRS = frozenset({"plans", "handoff", "handoffs"})
_IGNORED_FILES = frozenset(
    {
        "agent-practice-sprawl.toml",
        "agent-practice-docs.toml",
        "ci.yml",
        "ci.yaml",
        ".gitlab-ci.yml",
        "uv.lock",
        "cargo.lock",
        "package-lock.json",
        "pnpm-lock.yaml",
    }
)
_SURFACE_FILES = frozenset({"pyproject.toml", "makefile", "cargo.toml", "package.json"})
_SURFACE_SUFFIXES = frozenset({".toml", ".yaml", ".yml", ".service", ".timer"})
_SURFACE_DIRS = frozenset({"systemd", "config"})
_STEM_TOKENS = frozenset({"cli", "config", "settings", "install"})
_CODE_SUFFIXES = frozenset(
    {
        ".py",
        ".rs",
        ".ts",
        ".tsx",
        ".js",
        ".mjs",
        ".sh",
        ".bash",
        ".qml",
        ".cpp",
        ".cc",
        ".h",
        ".hpp",
    }
)
_TOKEN_SPLIT_RE = re.compile(r"[_-]+")
_FEATURE_SUBJ_RE = re.compile(
    r"^(?:feat(?:\([^)]*\))?:\s*|(?:add|support|expose|implement|wire|enable|introduce|allow|pin)\b)",
    re.IGNORECASE,
)
_DOC_REPO_RE = re.compile(
    r"^(?:doc-drift \(([^)]+)\):|([^:\s]+): agent-practice-docs check failed$)"
)


def _is_doc_path(raw: str) -> bool:
    parts = tuple(map(str.lower, Path(raw).parts))
    tail = parts[-1] if parts else ""
    in_docs = parts[:1] == ("docs",) and not _NON_REF_DOC_DIRS.intersection(parts[1:2])
    ref_md = tail.endswith(".md") and any(("skills" in parts, in_docs))
    return any((tail in _DOC_BASENAMES, ref_md))


def _is_test_or_meta(raw: str) -> bool:
    p = Path(raw)
    name = p.name.lower()
    parts = tuple(part.lower() for part in p.parts)
    markers = (
        name in _IGNORED_FILES,
        parts[:2] == (".github", "workflows"),
        name.endswith(".md"),
        "tests" in parts,
        name.startswith("test_"),
        name.endswith("_test.py"),
        ".test." in name,
        ".spec." in name,
        any(part.startswith(".agent-practice-") for part in parts),
    )
    return any(markers)


def _is_cli_or_config(raw: str) -> bool:
    if _is_test_or_meta(raw):
        return False
    p = Path(raw)
    name = p.name.lower()
    dirs = tuple(part.lower() for part in p.parts[:-1])
    stem_tokens = set(_TOKEN_SPLIT_RE.split(p.stem.lower()))
    signals = (
        name in _SURFACE_FILES,
        p.suffix.lower() in _SURFACE_SUFFIXES,
        bool(_SURFACE_DIRS.intersection(dirs)),
        dirs[:1] == ("scripts",),
        bool(_STEM_TOKENS.intersection(stem_tokens)),
    )
    return any(signals)


def _is_code_path(raw: str) -> bool:
    return not _is_test_or_meta(raw) and Path(raw).suffix.lower() in _CODE_SUFFIXES


def _commit_has_surface_change(subject: str, files: Sequence[str]) -> bool:
    has_feature = bool(_FEATURE_SUBJ_RE.match(subject.strip())) and any(
        _is_code_path(path) for path in files
    )
    return has_feature or any(_is_cli_or_config(path) for path in files)


def _parse_git_log(stdout: str) -> list[tuple[str, list[str]]]:
    commits: list[tuple[str, list[str]]] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if line.startswith("COMMIT:"):
            commits.append((line.removeprefix("COMMIT:"), []))
        elif line and commits:
            commits[-1][1].append(line)
    return commits


def _no_doc_edit(commit: tuple[str, list[str]]) -> bool:
    return not any(_is_doc_path(path) for path in commit[1])


def scan_commit_drift(
    repo: Path, run: ExecFn, *, now: float | None = None
) -> list[str]:
    """Flag recent feature/CLI/config commits that landed after the latest doc edit."""
    if not (repo / ".git").exists():
        return []
    moment = time.time() if now is None else now
    cutoff = max(0, int(moment - _DOC_WINDOW_S))
    until = [f"--until=@{int(now)}"] if now is not None else []
    cmd = [
        "git",
        "-C",
        str(repo),
        "log",
        "--no-merges",
        f"--since=@{cutoff}",
        *until,
        "--name-only",
        "--format=COMMIT:%s",
    ]
    res = run(cmd, repo)
    if res.returncode != 0:
        return []
    uncovered = takewhile(_no_doc_edit, _parse_git_log(res.stdout))
    drifted = sum(
        _commit_has_surface_change(subject, files) for subject, files in uncovered
    )
    return (
        [
            f"doc-drift ({repo.name}): recent feature/CLI/config commits without doc updates x{drifted}"
        ]
        if drifted
        else []
    )


def _count_drift_issues(stdout: str) -> int:
    parsed = jsontypes.loads_object(stdout) or Obj()
    summary = parsed.get("summary")
    raw_counts = summary.get("by_type") if isinstance(summary, Obj) else None
    if not isinstance(raw_counts, Obj):
        return 0
    vals = [raw_counts.get(kind) for kind in _DRIFT_DOC_TYPES]
    return sum(val for val in vals if type(val) is int and val > 0)


def scan_docs_check(repo: Path, run: ExecFn) -> list[str]:
    """Run ``agent-practice-docs check --strict --json`` and flag failures or stale docs."""
    if not (repo / "agent-practice-docs.toml").is_file():
        return []
    res = run(["agent-practice-docs", "check", "--strict", "--json"], repo)
    if res.returncode == TIMED_OUT:
        return [f"{repo.name}: Docs check unavailable (exit {res.returncode})"]
    if res.returncode != 0:
        return [f"{repo.name}: agent-practice-docs check failed"]
    drifted = _count_drift_issues(res.stdout)
    return (
        [
            f"doc-drift ({repo.name}): agent-practice-docs flagged stale/drifted docs x{drifted}"
        ]
        if drifted
        else []
    )


def scan_repo_docs(repo: Path, run: ExecFn, *, now: float | None = None) -> list[str]:
    """Return deterministic doc-drift and ``agent-practice-docs`` findings for ``repo``."""
    return [*scan_docs_check(repo, run), *scan_commit_drift(repo, run, now=now)]


def extract_doc_repo(text: str) -> str | None:
    """Return the repository name if ``text`` is a doc-drift or docs-check finding."""
    hit = _DOC_REPO_RE.match(text)
    found = next(filter(None, hit.groups()), "") if hit else ""
    return found.strip() or None


def is_doc_finding(text: str) -> bool:
    """Return True when ``text`` should route to a doc-garden worker."""
    return extract_doc_repo(text) is not None
