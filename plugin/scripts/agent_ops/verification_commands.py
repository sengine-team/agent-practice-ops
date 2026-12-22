"""Verification commands."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.verification_link_git import repository_ids
from agent_ops.verification_live import verify_live
from agent_ops.verification_mark import mark_plan
from agent_ops.verification_receipt import FAILING, receipts_for, rows_of
from agent_ops.verification_scratch import Limits
from agent_ops.verification_status import refusals
from agent_ops.verification_verify import (
    NoContractError,
    VerifyRequest,
    verify_sha,
)

if TYPE_CHECKING:
    import argparse


def exit_code(receipt: dict[str, object]) -> int:
    rows = rows_of(receipt.get("units"))
    return int(any(row.get("verdict") in FAILING for row in rows))


def render(receipt: dict[str, object]) -> str:
    lines = [f"receipt {receipt.get('id')}  commit {receipt.get('commit')}"]
    for row in rows_of(receipt.get("units")):
        said = str(row.get("verdict"))
        skipped = any(c.get("outcome") == "not-run" for c in rows_of(row.get("checks")))
        shown = "shipped (sha)" if said == "shipped" and skipped else said
        lines.append(
            f"{row.get('id')!s:<8} {shown:<14} {row.get('note') or ''}".rstrip()
        )
    return "\n".join(lines) + "\n"


def resolve_path(raw: object, cwd: Path) -> Path:
    path = Path(str(raw))
    return path if path.is_absolute() else cwd / path


def verify_command(args: argparse.Namespace, cwd: Path) -> int:
    contract = getattr(args, "contract", None)
    live = bool(getattr(args, "live", False))
    mark = bool(getattr(args, "mark", False))
    if mark and (not live or contract):
        _ = sys.stderr.write(
            "agent-ops plan verify: --mark needs --live and the plan's own contract\n"
        )
        return 2
    request = VerifyRequest(
        repo=resolve_path(getattr(args, "repo", None) or cwd, cwd),
        plan=resolve_path(args.plan, cwd),
        sha="" if live else str(args.sha),
        contract=resolve_path(contract, cwd) if contract else None,
        units=tuple(str(u) for u in args.units),
        limits=Limits(float(args.check_timeout), float(args.total_timeout)),
    )
    try:
        receipt = verify_live(request) if live else verify_sha(request)
    except NoContractError:
        _ = sys.stdout.write(f"{args.plan}: no-contract\n")
        return 2
    except (OSError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops plan verify: {exc}\n")
        return 2
    _ = sys.stdout.write(render(receipt))
    return _mark(receipt) if mark else exit_code(receipt)


def _mark(receipt: dict[str, object]) -> int:
    if found := refusals(receipt):
        _ = sys.stderr.write(
            "agent-ops plan verify: not marked: " + "; ".join(found) + "\n"
        )
        return 1
    try:
        marked = mark_plan(receipt)
    except (OSError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops plan verify: not marked: {exc}\n")
        return 1
    _ = sys.stdout.write(
        f"marked implemented on branch {marked.branch} commit {marked.commit}\n"
    )
    return 0


def show_receipts(args: argparse.Namespace, cwd: Path) -> int:
    repo = resolve_path(getattr(args, "repo", None) or cwd, cwd).resolve()
    top = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    root = Path(top).resolve() if top else repo
    try:
        plan = resolve_path(args.plan, cwd).resolve().relative_to(root).as_posix()
    except ValueError:
        _ = sys.stderr.write(
            "agent-ops plan receipts: plan is outside the repository\n"
        )
        return 2
    try:
        found = receipts_for(str(root), plan, repository_ids)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops plan receipts: {exc}\n")
        return 2
    for row in found[-max(int(args.limit), 0) :][::-1]:
        counts: dict[str, int] = {}
        for unit in rows_of(row.get("units")):
            said = str(unit.get("verdict"))
            counts[said] = counts.get(said, 0) + 1
        summary = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        _ = sys.stdout.write(
            f"{row.get('id')} {row.get('mode')} {str(row.get('commit'))[:12]} {summary}\n"
        )
    return 0
