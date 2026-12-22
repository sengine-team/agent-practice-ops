"""Operator CLI for immutable releases and offline fleet rehearsals."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import release_bundle as bundle
from agent_ops import release_inspect, release_reuse, release_rollout
from agent_ops import release_receipts as receipts
from agent_ops import release_transport as transport
from agent_ops.jsontypes import JsonObject
from agent_ops.release_fleet_cli import offline_rollout as _offline_rollout
from agent_ops.release_fleet_cli import register as register
from agent_ops.release_fleet_cli import release_store as _store
from agent_ops.release_fleet_cli import stage as _stage

# The drift gate reads releases through this module, fleet transport's public face.
PROBE_SECONDS = release_inspect.PROBE_SECONDS
current_release = transport.expected
default_store = _store
live_rows = release_inspect.live_rows

if TYPE_CHECKING:
    from pathlib import Path


class Arguments(argparse.Namespace):
    release_approval: str
    release_action: str | None
    release_commit: str
    release_offline: bool
    release_host: str
    release_id: str
    release_to: str | None
    release_plans: list[str]


def _report(args: Arguments, state: Path, store: Path, names: tuple[str, ...]) -> int:
    action = str(args.release_action)
    fixtures = state / "fixture"
    if args.release_offline:
        wanted = bundle.sha(args.release_id) if action == "verify" else ""
        report = transport.status(fixtures, names, wanted)
        print(json.dumps(report))
        return int(action != "status" and not report["ok"])
    return release_inspect.report(
        state,
        store,
        action,
        names=names,
        requested=args.release_id if action == "verify" else "",
    )


def _commit(args: Arguments, fixtures: Path, names: tuple[str, ...]) -> str:
    if args.release_action != "rollback":
        return bundle.sha(args.release_id)
    commit = bundle.sha(args.release_to) if args.release_to else ""
    if args.release_offline:
        return transport.previous(receipts.read(fixtures, sync=True), names[0], commit)
    return commit


def _plans_valid(args: Arguments) -> bool:
    return (
        bool(args.release_plans)
        and all(args.release_plans)
        and ("none" not in args.release_plans or len(args.release_plans) == 1)
    )


class _Target(NamedTuple):
    state: Path
    names: tuple[str, ...]
    commit: str
    artifact: Path


def _rollout(args: Arguments, repo: Path, store: Path, target: _Target) -> int:
    state, names, commit, artifact = target
    fixtures = state / "fixture"
    if not commit:
        raise ValueError(
            "Approved live rollback requires an explicit retained --to release"
        )
    if args.release_offline:
        if args.release_approval:
            raise ValueError("Offline rollout cannot consume a live approval")
        with release_reuse.building(fixtures, "rollout"):
            return _offline_rollout(fixtures, artifact, names, args.release_plans)
    if not args.release_approval:
        raise ValueError("Live rollout requires an existing --approval-id")
    from agent_ops.verification_release import require_full

    if not require_full(repo, commit):
        raise ValueError("Full candidate verification is required")
    operation = "install" if args.release_action == "rollout" else "rollback"
    plans = args.release_plans if operation == "install" else ["none"]
    with release_reuse.building(state, "rollout"):
        release_rollout.rollout(
            state,
            release_rollout.Request(
                artifact, plans, names, operation, args.release_approval
            ),
            lambda host, rev: (
                release_inspect.report(
                    state, store, "drift", names=(host,), requested=rev
                )
                == 0
            ),
        )
        return release_inspect.report(
            state, store, "verify", names=names, requested=commit
        )


def _offline_deploy(
    args: Arguments,
    fixture: Path,
    artifact: Path,
    host: str,
    commit: str,
) -> int | None:
    action = str(args.release_action)
    if not args.release_offline or action not in ("install", "rollback"):
        return None
    outcome = transport.Receiver(fixture, host).deploy(
        artifact, action, args.release_plans if action == "install" else ["none"]
    )
    event = JsonObject(host=host, result=outcome, transport="fixture", commit=commit)
    print(json.dumps(event))
    return 0 if outcome == "verified" else 1


def _rehearse(
    args: Arguments,
    fixture: Path,
    artifact: Path,
    host: str,
    commit: str,
) -> tuple[str, JsonObject]:
    details = JsonObject(commit=commit, transport="disabled")
    if args.release_action != "rehearse" or not args.release_offline:
        details["reason"] = (
            "use release rollout with an approved decision for the four-host rehearsal and install"
        )
        return "refused", details
    receiver = transport.Receiver(fixture, host)
    try:
        manifest = bundle.read_manifest(artifact)
        with receiver.lock():
            setup = _stage(artifact, manifest, host)
            receipt = receiver.rehearse(artifact, setup)
        details.update(
            transport="fixture",
            fixture_event=receipt["event"],
            digest=manifest["digest"],
            fixture=setup,
            isolated_host=False,
        )
        return "offline-copy-only", details
    except (OSError, ValueError, subprocess.CalledProcessError, KeyError) as exc:
        _ = receipts.record(
            fixture,
            receipts.Receipt(host, "rehearse", "failed", uuid.uuid4().hex),
            JsonObject(commit=commit, transport="fixture"),
        )
        details["failure"] = str(exc)
        return "failed", details


def _individual(args: Arguments, target: _Target) -> int:
    state, names, commit, artifact = target
    fixtures = state / "fixture"
    action = str(args.release_action)
    for host in names:
        deployed = _offline_deploy(args, fixtures, artifact, host, commit)
        if deployed is not None:
            if deployed:
                return deployed
            continue
        result, details = _rehearse(args, fixtures, artifact, host, commit)
        event = receipts.record(
            state, receipts.Receipt(host, action, result, uuid.uuid4().hex), details
        )
        print(json.dumps(event))
        if result != "offline-copy-only":
            return 1
    print("Isolated fixture only. No live host evidence.", file=sys.stderr)
    return 0


def command(args: Arguments, state: Path, repo: Path) -> int:
    action = str(args.release_action)
    store = _store()
    state = state / "releases"
    try:
        if action == "build":
            print(bundle.build(repo, store, args.release_commit))
            return 0
        names = receipts.hosts(args.release_host if action != "status" else "all")
        if action in ("status", "drift", "verify"):
            return _report(args, state, store, names)
        fixtures = state / "fixture"
        commit = _commit(args, fixtures, names)
        artifact = store / commit / f"release-{commit}.tar.zst"
        if action in ("install", "rollout") and not _plans_valid(args):
            raise ValueError("--delivers none must stand alone")
        target = _Target(state, names, commit, artifact)
        if action == "rollout" or (
            action == "rollback" and not args.release_offline and args.release_approval
        ):
            return _rollout(args, repo, store, target)
        return _individual(args, target)
    except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
        print(f"Release refused: {exc}", file=sys.stderr)
    return 1


def show_version() -> int:
    try:
        print(json.dumps(bundle.version()))
    except (ValueError, OSError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
