"""From the main checkout, run, finish or release an approved remote run/unit/attempt.

Run takes the worker prompt on stdin. Finish collects the staged branch and
runs the approved unit check locally. Release requires a reachable idle pilot
and leaves its checkout and any unverified results available for inspection.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin/scripts"))

from agent_ops import claims, cli_parallel, divisions, integration, paths, runs, units

SCRIPTS = Path(__file__).resolve().parent


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def pilot(action: str, attempt: str, base: str) -> None:
    _ = subprocess.run(
        ["bash", str(SCRIPTS / "remote-workspace.bash"), action, attempt, base],
        check=True,
    )


def launch(repo: Path, attempt: str, slot: Path) -> None:
    run_id, unit, _ = attempt.split("/")
    tree = integration.unit_worktree(repo, run_id, unit)
    branch = integration.unit_branch(run_id, unit)
    require(not slot.exists(), "A remote attempt still needs reconciliation")
    require(not tree.exists(), "Unit checkout already exists")
    base = git(
        "rev-parse",
        "--verify",
        f"refs/heads/{integration.integration_branch(run_id)}^{{commit}}",
    )
    with runs.locked_run(run_id) as run:
        if not run or run.status != "running" or run.units_repo != str(repo):
            raise ValueError("Expected the active run on this checkout")
        state = units.plan_state(repo, run_id)
        if state.held or not state.approval:
            raise ValueError("Run is held or unapproved")
        plan = state.approval.units
        row = next((u for u in plan.units if u.id == unit), None)
        if not row or row.machine != "remote" or row.mode != "build":
            raise ValueError("Expected an approved remote build unit")
        if units.needs_consult(
            repo, run_id, row, plan.plan_sha
        ) and not units.consult_satisfied(repo, run_id, unit, plan.plan_sha):
            raise ValueError("Unit consultation still required")
        with (slot.parent / attempt.replace("/", ".")).open("x") as marker:
            _ = marker.write(base)
        claimed = claims.claim(
            repo,
            run_id,
            unit,
            attempt,
            str(tree),
            branch,
            time.time(),
            base=base,
            run_locked=True,
            active_run=run,
            machine="remote",
        )
        if isinstance(claimed, str):
            raise ValueError(claims.EXPLAIN[claimed])
        try:
            runs.atomic_write(slot, attempt)
        except OSError:
            if claims.release_remote(repo, run_id, claimed, time.time()):
                slot.unlink(missing_ok=True)
            raise
    try:
        pilot("prepare", attempt, base)
        with runs.locked_run(run_id) as active:
            require(
                active is not None and active.status == "running",
                "Run no longer active",
            )
            state = units.plan_state(repo, run_id)
            require(
                not state.held
                and state.approval is not None
                and state.approval.units == plan,
                "Plan changed during preparation",
            )
            require(
                not claims.expired(claimed, time.time()),
                "Lease expired during preparation",
            )
            require(
                claims.renew(
                    repo,
                    run_id,
                    unit,
                    attempt,
                    time.time(),
                    machine="remote",
                    run_locked=True,
                ),
                "Cannot renew for launch",
            )
    except (OSError, ValueError, subprocess.CalledProcessError):
        if claims.release_remote(repo, run_id, claimed, time.time()):
            slot.unlink()
        raise
    pilot("run", attempt, base)


def finish(repo: Path, run_id: str, held: claims.Claim) -> None:
    require(
        not claims.expired(held, time.time()),
        "Lease expired. Inspect retained work and release.",
    )
    pilot("collect", held.holder, held.base)
    tip = git("rev-parse", "--verify", f"refs/heads/agent-ops/{held.holder}^{{commit}}")
    tree = integration.unit_worktree(repo, run_id, held.unit)
    branch = integration.unit_branch(run_id, held.unit)
    require(
        (str(tree), branch) == (held.worktree, held.branch), "Unexpected claim checkout"
    )
    if not tree.exists():
        _ = subprocess.run(
            ["git", "worktree", "add", "-b", branch, str(tree), tip], check=True
        )
    require(
        git("-C", str(tree), "symbolic-ref", "HEAD") == f"refs/heads/{branch}"
        and git("-C", str(tree), "rev-parse", "HEAD") == tip
        and not git("-C", str(tree), "status", "--porcelain"),
        "Expected clean assigned branch at the collected commit",
    )
    require(
        cli_parallel.cmd_units_done(
            held.unit, str(tree), {runs.ENV_RUN_ID: run_id}, time.time(), remote=held
        )
        == 0,
        "Local unit verification failed",
    )


def coordinate(action: str, attempt: str) -> None:
    main_host = os.environ.get("AGENT_OPS_MAIN_HOST", "")
    require(bool(main_host), "Set AGENT_OPS_MAIN_HOST to the coordinating host")
    require(platform.node().split(".")[0] == main_host, f"Run from {main_host}")
    if reason := divisions.require_orchestrator(os.environ):
        raise ValueError(reason)
    require(
        re.fullmatch(
            r"[a-zA-Z0-9][\w-]*/[a-z0-9][a-z0-9-]*/[a-zA-Z0-9][\w-]*", attempt, re.ASCII
        )
        is not None,
        "Expected run/unit/attempt",
    )
    repo = Path.cwd()
    run_id, unit, _ = attempt.split("/")
    root = paths.state_dir() / "remote-units"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    slot = root / "active"
    with runs.file_lock(slot):
        if action == "run":
            launch(repo, attempt, slot)
            return
        require(slot.read_text() == attempt, "Wrong active attempt")
        held = claims.held_by(repo, run_id, attempt)
        if not held or held.machine != "remote" or held.unit != unit:
            raise ValueError("No matching remote lease")
        require(
            held.worktree == str(integration.unit_worktree(repo, run_id, unit)),
            "Wrong source checkout",
        )
        if action == "finish":
            finish(repo, run_id, held)
        elif action == "release":
            pilot("status", attempt, held.base)
        else:
            raise ValueError("Unknown operation")
        require(
            claims.release_remote(repo, run_id, held, time.time()),
            "Attempt changed during reconciliation",
        )
        slot.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("action", choices=["run", "finish", "release"])
    _ = parser.add_argument("attempt")
    args = parser.parse_args()
    try:
        coordinate(args.action, args.attempt)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
