"""Verification patch."""

from __future__ import annotations

import subprocess
from pathlib import Path

GIT_TIMEOUT_SECONDS = 10.0


def run_git_command(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(["git", *args], 1, "", "")


def _patch_text(repo: Path, commit: str) -> str:
    parents = run_git_command(repo, "rev-list", "--parents", "-n", "1", commit)
    parts = parents.stdout.split()
    if parents.returncode != 0 or not parts:
        raise ValueError(f"cannot read patch for {commit}")
    if len(parts) > 2:
        shown = run_git_command(repo, "diff", "--no-color", f"{commit}^1", commit)
    else:
        shown = run_git_command(repo, "show", "--pretty=format:", "--no-color", commit)
    if shown.returncode != 0 or not shown.stdout.strip():
        raise ValueError(f"cannot read patch for {commit}")
    return shown.stdout


def patch_id(repo: Path, commit: str) -> str:
    try:
        hashed = subprocess.run(
            ["git", "patch-id", "--stable"],
            input=_patch_text(repo, commit),
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"cannot compute patch-id for {commit}") from exc
    token = hashed.stdout.split()
    if hashed.returncode != 0 or not token:
        raise ValueError(f"cannot compute patch-id for {commit}")
    return token[0]


def resolve_commit(repo: Path, raw: str) -> str:
    parsed = run_git_command(repo, "rev-parse", "--verify", f"{raw}^{{commit}}")
    if parsed.returncode != 0:
        raise ValueError(f"unknown commit: {raw}")
    return parsed.stdout.strip()


def is_ancestor(repo: Path, commit: str, of: str) -> bool:
    found = run_git_command(repo, "merge-base", "--is-ancestor", commit, of)
    return found.returncode == 0


def has_own_work(repo: Path, commit: str, target: str) -> bool:
    """Whether ``commit`` holds a non-merge commit that ``target`` lacked."""
    if not target:
        return False
    found = run_git_command(
        repo, "rev-list", "--no-merges", "-n", "1", f"{target}..{commit}"
    )
    return found.returncode == 0 and bool(found.stdout.strip())


def common_dir(repo: Path) -> str:
    found = run_git_command(
        repo, "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    if found.returncode != 0 or not found.stdout.strip():
        return str(repo.resolve())
    return str(Path(found.stdout.strip()).resolve())


def _origin_key(repo: Path) -> str:
    found = run_git_command(repo, "config", "--get", "remote.origin.url")
    url = found.stdout.strip()
    if found.returncode != 0 or not url:
        return ""
    scheme, sep, rest = url.partition("://")
    host, colon, path = url.partition(":")
    if sep and scheme != "file":
        host, _, path = rest.partition("/")
    elif sep or not colon or "/" in host:
        host, path = "", str((repo / (rest if sep else url)).resolve())
    where = f"{host.rpartition('@')[2].lower()}/{path.strip('/')}"
    return "origin:" + where.removesuffix(".git")


def repository_ids(repo: Path) -> list[str]:
    """Names that say which repository a checkout belongs to."""
    return [name for name in (common_dir(repo), _origin_key(repo)) if name]
