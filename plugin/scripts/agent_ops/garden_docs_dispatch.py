"""Cooldown-guarded doc-garden worker dispatch for ``agent_ops.garden``."""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple, Protocol

from agent_ops import divisions, garden_docs, jsontypes, paths, runs
from agent_ops.commands import CommandResult, make_runner
from agent_ops.jsontypes import JsonObject as Obj
from agent_ops.projects_root import projects_root

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.garden_host import ExecFn

_COOLDOWN_S = 7 * 86400.0
_MAX_DIRECT_WORKERS = 3
_COUNT_RE = re.compile(r"(?:^|\s)x\d+\b")
_RECEIPT_RE = re.compile(
    r"(?=launched d-|queued q-)(launched|queued) ([dq]-[0-9]{8}-[0-9]{4}-[0-9a-f]{4})"
)


class DocEntry(Protocol):
    """Minimal finding record accepted by ``dispatch_doc_garden``."""

    @property
    def key(self) -> str: ...

    @property
    def text(self) -> str: ...


@dataclass(frozen=True)
class DocGardenResult:
    """Summary of one direct ``--doc-garden`` dispatch pass."""

    dispatched: tuple[str, ...]
    failed: tuple[str, ...] = ()
    queued: tuple[str, ...] = ()


class _FindingItem(NamedTuple):
    key: str
    text: str


def _default_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
    program, *args = argv
    return make_runner(program, seconds=45.0)(args)


def cooldown_path() -> Path:
    """Return the shared per-repo doc-garden cooldown store path."""
    return paths.state_dir() / "garden" / "doc-garden-cooldowns.json"


def _prune_cooldowns(raw: object, now: float) -> dict[str, float]:
    items = raw.items() if isinstance(raw, Obj) else ()
    return {
        name: float(val)
        for name, val in items
        if isinstance(val, (int, float))
        and not isinstance(val, bool)
        and now - float(val) < _COOLDOWN_S
    }


def _read_cooldowns(now: float) -> dict[str, float]:
    target = cooldown_path()
    raw = target.read_text("utf-8") if target.is_file() else ""
    return _prune_cooldowns(jsontypes.loads_object(raw), now)


def _record_cooldown(repo_name: str, now: float) -> dict[str, float]:
    target = cooldown_path()
    with divisions.file_lock(target):
        raw = target.read_text("utf-8") if target.is_file() else ""
        if raw.strip() and jsontypes.loads_object(raw) is None:
            return {repo_name: now}
        recent = _prune_cooldowns(jsontypes.loads_object(raw), now)
        recent[repo_name] = now
        runs.atomic_write(target, json.dumps(recent, indent=2) + "\n")
        return recent


def _resolve_repo(repo_name: str) -> str:
    for div in divisions.load_divisions().values():
        for repo in div.repos:
            if repo.name == repo_name:
                return str(repo)
    candidate = projects_root() / repo_name
    return str(candidate) if (candidate / ".git").exists() else repo_name


def read_dispatch_receipt(stdout: str, target: str) -> tuple[str, str] | None:
    """Read one tagged receipt from a successful dispatch's stdout."""
    tagged = re.findall(r"^dispatch-receipt (.*)$", stdout, re.MULTILINE)
    if len(tagged) == 1 and (match := _RECEIPT_RE.fullmatch(tagged[0])):
        return match[1].replace("launched", "dispatched"), match[2]
    _ = sys.stderr.write(
        f"agent-ops: dispatch for {target} succeeded without a unique valid receipt\n"
    )
    return None


def _doc_task_text(repo_name: str, reasons: Sequence[str]) -> str:
    joined = "; ".join(reasons)
    return (
        f"Doc-garden pass for {repo_name} ({joined}). "
        "Sweep recent commits since the last doc update, update the manual, README, "
        "reference/feature docs, and skills with concrete detail for changed CLI flags, "
        "config, and behavior, clear agent-practice-docs stale/drifted findings, "
        "run repo docs and CI gates, commit cleanly, and file a gate: pass info brief"
        " that includes `commit: <full SHA>` of the branch tip."
    )


def _eligible_groups[TEntry: DocEntry](
    items: Sequence[TEntry], recent: Mapping[str, float]
) -> list[tuple[str, list[TEntry]]]:
    grouped: dict[str, list[TEntry]] = {}
    for item in items:
        repo_name = garden_docs.extract_doc_repo(item.key)
        if repo_name and repo_name not in recent:
            grouped.setdefault(repo_name, []).append(item)
    return list(grouped.items())


def _dispatch_one_repo(
    repo_name: str, reasons: Sequence[str], now: float, run: ExecFn
) -> tuple[str, dict[str, float]]:
    target = _resolve_repo(repo_name)
    argv = [
        "agent-ops",
        "dispatch",
        target,
        _doc_task_text(repo_name, reasons),
        "--mode",
        "build",
        "--scope=docs-only",
        "--workload",
        "docs",
        "--name",
        f"doc-garden-{repo_name}",
        "--receipt",
    ]
    res = run(argv, None)
    if res.returncode != 0:
        return "failed", {}
    recent = _record_cooldown(repo_name, now)
    receipt = read_dispatch_receipt(res.stdout, repo_name)
    return (receipt[0] if receipt else "failed"), recent


def dispatch_doc_garden[TEntry: DocEntry](
    div: str, items: Sequence[TEntry], state: Obj, now: float, run: ExecFn
) -> list[TEntry]:
    """Dispatch at most one cooldown-guarded doc-garden worker; return failed items."""
    if not items:
        return []
    recent = {**_prune_cooldowns(state.get("doc_garden"), now), **_read_cooldowns(now)}
    eligible = _eligible_groups(items, recent)
    if not eligible:
        state["doc_garden"] = recent
        return []
    repo_name, group = eligible[0]
    outcome, recorded = _dispatch_one_repo(repo_name, [e.text for e in group], now, run)
    if recorded:
        state["doc_garden"] = recorded
    return group if outcome == "failed" else []


def _to_finding_item(line: str) -> _FindingItem:
    return _FindingItem(" ".join(_COUNT_RE.sub("", line).split()), line)


def run_doc_garden(
    division: str | None,
    findings: Sequence[str],
    *,
    now: float | None = None,
    dry_run: bool = False,
    exec_fn: ExecFn | None = None,
) -> DocGardenResult:
    """Dispatch doc-garden workers for drifted repos using shared per-repo cooldown."""
    moment = time.time() if now is None else now
    items = list(map(_to_finding_item, findings))
    eligible = _eligible_groups(items, _read_cooldowns(moment))[:_MAX_DIRECT_WORKERS]
    if dry_run:
        return DocGardenResult(tuple(dict(eligible)))
    runner = exec_fn or _default_exec
    buckets: dict[str, list[str]] = {"dispatched": [], "queued": [], "failed": []}
    for repo_name, group in eligible:
        outcome, _recorded = _dispatch_one_repo(
            repo_name, [e.text for e in group], moment, runner
        )
        buckets[outcome].append(repo_name)
    return DocGardenResult(
        dispatched=tuple(buckets["dispatched"]),
        queued=tuple(buckets["queued"]),
        failed=tuple(buckets["failed"]),
    )
