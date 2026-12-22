"""Publish the full reviewed unit map under the scheduler and lease locks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    claims,
    dispatch_lock,
    divisions,
    handoff_identity,
    integrate,
    integration,
    paths,
    runs,
    units,
)
from agent_ops.cli_io import err, out
from agent_ops.unit_scope import (
    ADMISSION,
    REQUIRED,
    encode,
    record,
    require,
)

if TYPE_CHECKING:
    import argparse

    from agent_ops.jsontypes import JsonObject

from agent_ops.scope_admission import OPS as OPS
from agent_ops.scope_admission import save as _save
from agent_ops.scope_admission import transition as _transition
from agent_ops.scope_review import MANIFEST as MANIFEST
from agent_ops.scope_review import TEST as TEST
from agent_ops.scope_review import review_scope as _review


def register(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument("run")
    _ = parser.add_argument(
        "--request",
        type=Path,
        required=True,
        help="JSON containing binding, create and configs",
    )
    _ = parser.add_argument(
        "--stage",
        choices=("preview", "ops", "staff", "owner", "publish"),
        default="preview",
    )
    _ = parser.add_argument("--expected", default="")
    _ = parser.add_argument(
        "--evidence", default="", help="decision or review ID for this revision"
    )


def _destination(repo: Path, run: str, root: Path) -> Path:
    folder = units.units_dir(repo, run)
    if (
        not folder
        or folder.resolve() != folder
        or root.resolve() != root
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o022
    ):
        raise claims.FileScopeError("unsafe scope destination")
    return folder


def execute(args: argparse.Namespace) -> JsonObject:
    from agent_ops import worker_slots

    run = str(args.run)
    initial = runs.load_run(run)
    if not initial or not initial.units_repo:
        raise claims.FileScopeError("no units repo")
    repo = Path(initial.units_repo).resolve()
    root = paths.run_dir(run)
    folder = _destination(repo, run, root)
    leases = claims.claims_dir(folder)
    with dispatch_lock.tick_lock(folder) as held:
        require(held, "tick in progress")
        with (
            integrate.integration_lock(folder, run),
            runs.file_lock(root / "run.json"),
            runs.file_lock(leases),
        ):
            saved = runs.load_run(run)
            if (
                not saved
                or saved.id != run
                or saved.units_repo != str(repo)
                or saved.status != "paused"
            ):
                raise claims.FileScopeError("require matching paused run")
            require(
                not worker_slots.occupied(run)
                and not any(leases.glob("*.json"))
                and not any(
                    (s := runs.load_session(sid)) and s.run_id == run
                    for sid in saved.sessions
                ),
                "worker drain unverified",
            )
            payload, approval = _review(repo, run, folder, Path(args.request))
            return _transition(root, payload, approval, args, repo)


def command(args: argparse.Namespace) -> int:
    try:
        out(encode(execute(args)).decode().strip())
    except (
        OSError,
        ValueError,
        integrate.IntegrateError,
        integration.IntegrationError,
    ) as exc:
        err(str(exc))
        return 1
    return 0


def require_before_init(run_id: str) -> None:
    """Opt in before units become visible to scheduling."""
    root = paths.run_dir(run_id)
    require(
        divisions.require_orchestrator(os.environ) is None
        and handoff_identity.is_live_leader(OPS),
        "managed Ops lead required",
    )
    with runs.file_lock(root / "run.json"):
        run = runs.load_run(run_id)
        require(
            run and not run.units_repo and run.status != "ended",
            "require scope before attaching units",
        )
        require(
            root.resolve() == root
            and root.stat().st_uid == os.getuid()
            and not root.stat().st_mode & 0o022
            and record(root / ADMISSION) is None,
            "unsafe run or already published",
        )
        _save(root / REQUIRED, encode({"run": run_id}))
