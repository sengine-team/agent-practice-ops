"""Read-only comparison of proposed writes with peer rows and recorded builds."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_overlap,
    dispatch_worker,
)
from agent_ops.dispatch_worktree_plan import plan_link_pairs
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Sequence


from agent_ops.dispatch_preview_store import Scope as _Scope
from agent_ops.dispatch_preview_store import root as _root
from agent_ops.dispatch_preview_store import stored as _stored


def _candidate(
    index: int, raw: object, parser: argparse.ArgumentParser
) -> _Scope | None:
    if not is_list(raw) or len(raw) < 2:
        raise ValueError("expected [repo, task, ...flags]")
    args = [arg for arg in raw if isinstance(arg, str)]
    if len(args) != len(raw):
        raise ValueError("expected string arguments")
    opts = parser.parse_args(args)
    if opts.mode != "build":
        return None
    repo = dispatch_worker.resolve_repo(opts.repo)
    paths = tuple(str(p) for p in opts.write_path)
    for name in paths:
        if (
            not dispatch_overlap.valid_path(name)
            or (repo / name).is_dir()
            or (repo / name).resolve() != repo / name
        ):
            raise ValueError(f"expected an exact repository file: {name!r}")
    return _Scope(
        f"batch[{index}]",
        _root(repo),
        paths,
        plan_link_pairs(tuple(opts.plan), tuple(opts.unit)),
    )


def _report(scope: _Scope, peers: Sequence[_Scope], problem: str) -> JsonObject:
    conflicts: list[str] = []
    unknown = [problem] if problem else []
    if not scope.paths:
        unknown.append("supply --write-path for every intended file")
    for peer in peers:
        if scope is peer or scope.repo != peer.repo:
            continue
        for plan, unit in sorted(set(scope.links).intersection(peer.links)):
            conflicts.append(f"{peer.label} claims {plan}#{unit}")
        if not peer.paths:
            unknown.append(f"check missing write paths for {peer.label}")
        conflicts.extend(
            f"{peer.label} claims {b} against {a}"
            for a in scope.paths
            for b in peer.paths
            if a == b or a.startswith(b + "/") or b.startswith(a + "/")
        )
    return JsonObject(
        scope="overlap" if conflicts else "unknown" if unknown else "independent",
        conflicts=conflicts,
        unresolved=unknown,
    )


def preview(
    rows: Sequence[object], parser: argparse.ArgumentParser
) -> list[JsonObject]:
    """Compare declared scopes only. Never grant admission or modify the queue."""
    reports: list[JsonObject] = []
    candidates: dict[int, _Scope] = {}
    problem = ""
    for index, row in enumerate(rows):
        try:
            scope = _candidate(index, row, parser)
        except (
            ValueError,
            OSError,
            RuntimeError,
            argparse.ArgumentError,
            SystemExit,
        ) as exc:
            reports.append(JsonObject(scope="invalid", error=str(exc)))
            problem = "one or more batch scopes could not be parsed"
            continue
        if scope:
            candidates[index] = scope
        reports.append(JsonObject(scope="not-build"))
    if candidates:
        peers = list(candidates.values())
        try:
            _stored(peers)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, RecursionError):
            problem = "verify worktree and queue records before dispatch"
        for index, scope in candidates.items():
            reports[index] = _report(scope, peers, problem)
    return reports
