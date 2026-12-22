"""Batch object and reachability checks by local repository, without fetching."""

from __future__ import annotations

import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping

_HASH = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_LIMIT = 8192


def _git(repo: str, args: list[str], refs: list[str]) -> list[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", repo, *args],
        input="\n".join(refs) + "\n",
        text=True,
        capture_output=True,
        env=env,
        timeout=8,
        check=True,
    ).stdout.splitlines()


def _cached_ancestry(old: object, tip: str, sha: str) -> str | None:
    if not isinstance(old, JsonObject) or old.get("tip") != tip:
        return None
    value = old.get(sha)
    return str(value) if value in ("on master", "off master") else None


def _cache_tip(git: Path, tip: str) -> str:
    # Deepening or grafts can alter ancestry without moving master.
    if not git.is_dir() or (git / "shallow").exists() or (git / "info/grafts").exists():
        return ""
    return tip


def _outside_tip(repo: str, tip: str, pending: list[str]) -> set[str]:
    args = ["rev-list", "--stdin", f"--max-count={_LIMIT + 1}"]
    outside = _git(repo, args, ["^" + tip, *pending])
    if len(outside) > _LIMIT:
        raise ValueError("excessive divergent history")
    return set(outside)


def _objects(repo: str, shas: list[str]) -> tuple[str, list[str]]:
    args = ["cat-file", "--batch-check=%(objectname) %(objecttype)"]
    lines = _git(repo, args, ["refs/heads/master", *shas])
    if len(lines) != len(shas) + 1:
        raise ValueError("incomplete object batch")
    tip, _, kind = lines[0].partition(" ")
    if kind != "commit" or not _HASH.fullmatch(tip):
        raise ValueError("missing master")
    return tip, lines


def _check(repo: str, shas: list[str], old: object) -> JsonObject:
    path = Path(repo)
    if not path.is_absolute() or not (path / ".git").exists():
        return JsonObject(dict.fromkeys(shas, "missing repository"))
    if any(not _HASH.fullmatch(sha) for sha in shas):
        raise ValueError("invalid commit")
    tip, lines = _objects(repo, shas)
    tip_key = _cache_tip(path / ".git", tip)
    if not tip_key:
        old = None
    results = JsonObject(tip=tip_key)
    pending: list[str] = []
    for sha, line in zip(shas, lines[1:], strict=True):
        if line != f"{sha} commit":
            results[sha] = "missing commit"
        elif cached := _cached_ancestry(old, tip, sha):
            results[sha] = cached
        else:
            pending.append(sha)
    if pending:
        divergent = _outside_tip(repo, tip, pending)
        for sha in pending:
            results[sha] = "off master" if sha in divergent else "on master"
    return results


def verify(proofs: Mapping[str, JsonObject], cache: JsonObject | None = None) -> None:
    grouped: dict[str, set[str]] = defaultdict(set)
    for row in proofs.values():
        grouped[str(row["repo"])].add(str(row["commit"]))
    checked = JsonObject()
    for repo, shas in grouped.items():
        try:
            checked[repo] = _check(
                repo, sorted(shas), cache.get(repo) if cache else None
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            checked[repo] = JsonObject()
    for row in proofs.values():
        result = checked[str(row["repo"])]
        assert isinstance(result, JsonObject)
        row["ancestry"] = result.get(str(row["commit"]), "unknown ancestry")
    if cache is not None:
        cache.clear()
        cache.update(checked)
