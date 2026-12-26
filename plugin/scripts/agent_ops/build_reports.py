"""Record one report for a scoped dispatch tip, independently of merge eligibility."""

from __future__ import annotations

import os
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, build_scope, landing_scope, ledger
from agent_ops.config_guard import config_guard_for
from agent_ops.dispatch_worktree_store import state_root
from agent_ops.jsontypes import is_list
from agent_ops.modules import ModuleMap
from agent_ops.runs import log_event
from agent_ops.sidecars import require_orchestrator
from agent_ops.sprawl_api import SprawlModule

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree


def _check(rec: DispatchWorktree, tip: str, git: Runner) -> dict[str, object]:
    base = rec.base_commit
    result: dict[str, object] = {
        "division": rec.division,
        "repo": rec.repo,
        "branch": rec.branch,
        "base_commit": base,
        "scope": rec.scope,
        "mode": "observe",
        "outside": [],
        "result": "not-checked",
        "reason": "scope-diff-unavailable",
        "path_count": None,
    }

    def show(spec: str) -> str | None:
        blob = git(["-C", rec.repo, "show", spec])
        return blob.stdout if not blob.returncode else None

    try:
        if not base:
            return result
        diff = git(
            [
                "-C",
                rec.repo,
                "diff",
                "--name-only",
                "--no-renames",
                "-z",
                base,
                tip,
                "--",
            ]
        )
        if diff.returncode:
            return result
        paths = tuple(p for p in diff.stdout.split("\0") if p)
        result.update(path_count=len(paths), reason="no-module-map")
        guard = config_guard_for(Path(rec.repo), ())
        owner = None
        new = False
        if rec.scope == build_scope.EXISTING_MODULE_FIX:
            owner = ModuleMap(
                "sprawl-toml",
                rules=tuple(
                    SprawlModule(*r) for r in landing_scope.base_rules(show, base)
                ),
            ).owner_of
            new = bool(landing_scope.added_modules(show, base=base, tip=tip))
        outside = build_scope.outside_build_scope(
            rec.scope, paths, guard.denies, owner, new_module=new
        )
        result.update(
            result="outside" if outside else "in-scope",
            reason="",
            outside=[asdict(row) for row in outside],
        )
    except (ValueError, OSError):
        return result
    return result


def _matches(entry: ledger.Entry, dispatch: str, tip: str) -> bool:
    return (
        entry.fields.get("dispatch_id") == dispatch and entry.fields.get("tip") == tip
    )


def _deliver(root: Path, check: Mapping[str, object], dispatch: str, tip: str) -> str:
    title = f"scope report: {dispatch} changed paths outside {check['scope']}"
    division = str(check["division"])
    body = f"Checked tip {tip}\n"
    for item in briefs.list_briefs(
        division, state_dir=root, include_resolved=True, include_archived=True
    ):
        if (
            item.division == division
            and item.title == title
            and item.summary.startswith(body)
        ):
            return item.id
    rows = check["outside"]
    if not is_list(rows):
        raise ValueError("invalid scope report")
    for row in rows:
        if isinstance(row, dict):
            body += f"- {row['path']} ({row['reason']})\n"
    body += (
        f"agent-ops scope verdict {dispatch} --tip {tip} correct|false [--note TEXT]"
    )
    return briefs.add_brief(
        briefs.BriefInput(
            division,
            title,
            body,
            "info",
            repo=str(check["repo"]),
            notify=False,
            work="history",
        ),
        state_dir=root,
    ).id


def observe(rec: DispatchWorktree, tip: str, git: Runner, state: Path | None) -> None:
    if not rec.scope:
        return
    root = state_root(state)
    folder = root / "scope-checks"
    dispatch = rec.dispatch_id
    try:
        with briefs.file_lock(ledger.ledger_path(folder)):
            prior = [e for e in ledger.read(folder) if _matches(e, dispatch, tip)]
            check = next((e.fields for e in prior if e.kind == "scope-check"), None)
            if check is None:
                check = _check(rec, tip, git)
                ledger.append_durable(
                    folder,
                    "scope-check",
                    time.time(),
                    dispatch_id=dispatch,
                    tip=tip,
                    **check,
                )
            if check.get("result") == "outside" and not any(
                e.kind == "scope-delivered" for e in prior
            ):
                ident = _deliver(root, check, dispatch, tip)
                ledger.append_durable(
                    folder,
                    "scope-delivered",
                    time.time(),
                    dispatch_id=dispatch,
                    tip=tip,
                    brief_id=ident,
                )
    except Exception as exc:
        import logging

        diagnostic = RuntimeError(type(exc).__name__).with_traceback(exc.__traceback__)
        logging.getLogger(__name__).debug(
            "Failed to observe build scope", exc_info=diagnostic
        )
        log_event("scope-report-failed", dispatch=dispatch, tip=tip, error=str(exc))


def verdict(dispatch: str, tip: str, value: str, note: str, now: float) -> str:
    if rejected := require_orchestrator(os.environ):
        return rejected
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", tip) or value not in {
        "correct",
        "false",
    }:
        return "Specify a full tip SHA and a correct or false verdict."
    folder = state_root() / "scope-checks"
    with briefs.file_lock(ledger.ledger_path(folder)):
        check = next(
            (
                e
                for e in ledger.read(folder)
                if _matches(e, dispatch, tip)
                and e.kind == "scope-check"
                and e.fields.get("result") == "outside"
            ),
            None,
        )
        if not check:
            return "No outside report for this dispatch and tip."
        division = os.getenv("AGENT_OPS_DIVISION") or os.getenv("AGENT_RUNS_DIVISION")
        if division and division != check.fields.get("division"):
            return "Only the owning lead can record this verdict."
        ledger.append_durable(
            folder,
            "scope-verdict",
            now,
            dispatch_id=dispatch,
            tip=tip,
            verdict=value,
            note=note,
            caller=division or os.getenv("HERDR_PANE_ID") or "terminal",
        )
    return ""
