"""Bounded batch reads for pinned plan revisions and receipt commits."""

from __future__ import annotations

import re
import subprocess
import time
from collections import OrderedDict
from threading import RLock
from typing import TYPE_CHECKING, final

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

from agent_ops.division_plan_blobs import batch as batch
from agent_ops.division_plan_blobs import git_env as _git_env
from agent_ops.division_plan_blobs import iter_blob_texts as iter_blob_texts

_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_MAX_DIVERGENT = 8192
_EXACT_DEADLINE_SECONDS = 2.0
_EXACT_CHECK_SECONDS = 0.25


@final
class BlobCache[Value]:
    """Keep a bounded collection of values keyed by immutable Git blob IDs."""

    def __init__(self, capacity: int = 512) -> None:
        self._capacity = capacity
        self._values: OrderedDict[str, Value] = OrderedDict()
        self._lock = RLock()

    def get_or_create(self, blob: str, factory: Callable[[], Value]) -> Value:
        """Parse outside the lock so independent repository scans can overlap."""
        cached = self.get(blob)
        if cached is not None:
            return cached
        value = factory()
        with self._lock:
            self._values[blob] = value
            self._values.move_to_end(blob)
            if len(self._values) > self._capacity:
                self._values.popitem(last=False)
            return value

    def get(self, blob: str) -> Value | None:
        """Return a recent cached value, without retaining an absent marker."""
        with self._lock:
            cached = self._values.get(blob)
            if cached is not None:
                self._values.move_to_end(blob)
            return cached


def plan_blobs(output: str) -> dict[str, str]:
    """Return Markdown plan paths paired with their pinned blob IDs."""
    plans: dict[str, str] = {}
    for row in output.split("\0"):
        details, separator, plan = row.partition("\t")
        fields = details.split()
        if (
            separator
            and len(fields) == 3
            and fields[1] == "blob"
            and _SHA.fullmatch(fields[2])
            and plan.endswith(".md")
        ):
            plans[plan] = fields[2]
    return plans


def blob_texts(repo: Path, plans: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """Materialize text only for callers requesting the full mapping."""
    return {
        plan: (blob, text if isinstance(text, str) else text.read())
        for plan, blob, text in iter_blob_texts(repo, plans)
    }


def _exact_on_head(repo: Path, head: str, commits: Sequence[str]) -> frozenset[str]:
    """Certify reachability one candidate at a time after a bounded scan overflows."""
    deadline = time.monotonic() + _EXACT_DEADLINE_SECONDS
    reachable: set[str] = set()
    for commit in commits:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return frozenset(reachable)
        try:
            result = subprocess.run(
                ["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, head],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=min(_EXACT_CHECK_SECONDS, remaining),
                check=False,
                env=_git_env(),
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0:
            reachable.add(commit)
    return frozenset(reachable)


def _commits(repo: Path, head: str, shas: list[str]) -> list[str]:
    objects = batch(
        repo, ["cat-file", "--batch-check=%(objectname) %(objecttype)"], [head, *shas]
    )
    if objects is None:
        return []
    lines = objects.decode("ascii", "replace").splitlines()
    if len(lines) != len(shas) + 1 or lines[0] != f"{head} commit":
        return []
    return [
        sha
        for sha, line in zip(shas, lines[1:], strict=True)
        if line == f"{sha} commit"
    ]


def on_head(repo: Path, head: str, candidates: Sequence[str]) -> frozenset[str]:
    """Return valid commit candidates reachable from the exact observed head."""
    shas = sorted({sha for sha in candidates if _SHA.fullmatch(sha)})
    if not shas:
        return frozenset()
    commits = _commits(repo, head, shas)
    if not commits:
        return frozenset()
    outside = batch(
        repo,
        ["rev-list", "--stdin", f"--max-count={_MAX_DIVERGENT + 1}"],
        [f"^{head}", *commits],
    )
    if outside is None:
        return frozenset()
    divergent = frozenset(outside.decode("ascii", "replace").splitlines())
    if len(divergent) > _MAX_DIVERGENT:
        return _exact_on_head(
            repo, head, [sha for sha in commits if sha not in divergent]
        )
    return frozenset(sha for sha in commits if sha not in divergent)
