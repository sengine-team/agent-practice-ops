"""Plan acceptance lint, verify, receipts and commit-to-unit link commands."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import (
    verification_batch,
    verification_batch_checks,
    verification_full,
)
from agent_ops import verification_push as verification_push
from agent_ops.commands import make_runner
from agent_ops.verification_contract import parse_contract
from agent_ops.verification_evidence import (
    EvidenceOutcome as EvidenceOutcome,
)
from agent_ops.verification_evidence import (
    EvidenceRequest as EvidenceRequest,
)
from agent_ops.verification_evidence import (
    run_merge_evidence as run_merge_evidence,
)
from agent_ops.verification_links import LinkDraft, add_links, retract_link
from agent_ops.verification_live import verify_live as verify_live
from agent_ops.verification_nightly import Finding as Finding
from agent_ops.verification_nightly import due_today as due_today
from agent_ops.verification_nightly import reverify as reverify
from agent_ops.verification_nightly import stamp_done as stamp_done
from agent_ops.verification_status import lint_status
from agent_ops.verification_tier import (
    PolicyError,
    classify_diff,
    render_tier,
    run_tier,
)
from agent_ops.verification_verify import VerifyRequest as VerifyRequest

if TYPE_CHECKING:
    import argparse


from agent_ops.verification_commands import resolve_path as _path
from agent_ops.verification_commands import show_receipts as _receipts
from agent_ops.verification_commands import verify_command as _verify


class _Subparsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def configure_subparsers(sub: _Subparsers) -> None:
    configure_parser(sub.add_parser("plan", help="check plan acceptance"))
    verify = sub.add_parser(
        "verify", help="classify a diff and show or run its verification recipe"
    )
    _ = verify.add_argument("--repo", help="repository path (default: current repo)")
    _ = verify.add_argument("--base", help="base commit (default: HEAD~1)")
    _ = verify.add_argument("--candidate", help="candidate commit (default: HEAD)")
    _ = verify.add_argument("--target", help="target commit (default: base)")
    _ = verify.add_argument("--run", action="store_true", help="execute the recipe")
    _ = verify.add_argument(
        "--full",
        action="store_true",
        help="run and record the full check of a clean HEAD",
    )
    _ = verify.add_argument("--json", dest="json_out", action="store_true")
    verify_batch = sub.add_parser(
        "verify-batch", help="manage pending verification-batch state"
    )
    vb_sub = verify_batch.add_subparsers(dest="verify_batch_command", required=True)
    vb_clear = vb_sub.add_parser(
        "clear", help="safely archive and clear an orphaned pending verification batch"
    )
    _ = vb_clear.add_argument("--repo", help="repository path (default: current repo)")


def configure_parser(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="plan_command", required=True)
    lint = commands.add_parser("lint", help="validate a plan's acceptance contract")
    _ = lint.add_argument("plan", help="plan Markdown file")
    verify = commands.add_parser(
        "verify", help="run a plan's contract at one commit or live install"
    )
    _ = verify.add_argument("plan", help="plan Markdown file")
    target = verify.add_mutually_exclusive_group(required=True)
    _ = target.add_argument("--sha", help="commit to check")
    _ = target.add_argument(
        "--live", action="store_true", help="check the installed live binary"
    )
    _ = verify.add_argument("--contract", help="read the contract from this file")
    _ = verify.add_argument(
        "--mark",
        action="store_true",
        help="with --live, commit status implemented when every unit shipped",
    )
    _ = verify.add_argument("--repo", help="repository path (default: current repo)")
    _ = verify.add_argument("--unit", action="append", default=[], dest="units")
    _ = verify.add_argument("--check-timeout", type=float, default=300.0)
    _ = verify.add_argument("--total-timeout", type=float, default=1800.0)
    receipts = commands.add_parser("receipts", help="list a plan's receipts")
    _ = receipts.add_argument("plan", help="plan Markdown file")
    _ = receipts.add_argument("--repo", help="repository path (default: current repo)")
    _ = receipts.add_argument("--limit", type=int, default=10)
    links = commands.add_parser("links", help="record or retract commit-to-unit links")
    link_commands = links.add_subparsers(dest="links_command", required=True)
    add = link_commands.add_parser("add", help="append links for one or more commits")
    _ = add.add_argument("--repo", required=True, help="repository path")
    _ = add.add_argument("--commit", action="append", required=True, dest="commits")
    _ = add.add_argument("--plan", required=True, help="plan path")
    _ = add.add_argument("--unit", required=True, help="plan unit ID")
    _ = add.add_argument("--dispatch", required=True, help="dispatch or run ID")
    _ = add.add_argument("--recorded-by", default="agent-ops")
    retract = link_commands.add_parser("retract", help="cancel a link by appending")
    _ = retract.add_argument("link_id", help="link ID to cancel")
    _ = retract.add_argument("--recorded-by", default="agent-ops")


def lint(path: Path) -> int:
    """Validate without running checks or modifying the plan."""
    try:
        if parse_contract(path.read_text(encoding="utf-8")) is None:
            raise ValueError("no acceptance contract")
        if problem := lint_status(path):
            raise ValueError(problem)
    except (OSError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops plan lint: {path}: {exc}\n")
        return 2
    return 0


def _lint(args: argparse.Namespace, cwd: Path) -> int:
    plan = Path(str(getattr(args, "plan", "")))
    return lint(plan if plan.is_absolute() else cwd / plan)


def _links(args: argparse.Namespace, cwd: Path) -> int:
    try:
        if getattr(args, "links_command", "") == "add":
            repo = Path(str(args.repo))
            written = add_links(
                LinkDraft(
                    repo if repo.is_absolute() else cwd / repo,
                    tuple(str(item) for item in args.commits),
                    str(args.plan),
                    str(args.unit),
                    str(args.dispatch),
                    str(args.recorded_by),
                )
            )
            for link in written:
                _ = sys.stdout.write(f"{link.id}\n")
        else:
            _ = retract_link(str(args.link_id), str(args.recorded_by))
    except (OSError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops plan links: {exc}\n")
        return 2
    return 0


def cmd(args: argparse.Namespace, cwd: Path) -> int:
    handlers = {
        "lint": _lint,
        "verify": _verify,
        "receipts": _receipts,
        "links": _links,
    }
    handler = handlers.get(str(getattr(args, "plan_command", "")))
    if handler is None:
        _ = sys.stderr.write("agent-ops plan: unknown command\n")
        return 2
    return handler(args, cwd)


def _verify_master(repo: Path, candidate: str) -> int | None:
    try:
        batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
        if (
            batch is not None
            and verification_batch.enabled(batch)
            and batch.tip() == candidate
        ):
            with batch.lease():
                if batch.pending() or batch.tip() != candidate:
                    raise ValueError("Integration pending or master changed")
                result = verification_batch_checks.verify(batch, candidate, fresh=True)
                print(f"Full verification log: {result.log}", file=sys.stderr)
                return int(not result.passed or batch.tip() != candidate)
    except (OSError, ValueError) as exc:
        print(f"Cannot verify master: {exc}", file=sys.stderr)
        return 2
    return None


def cmd_verify_batch(args: argparse.Namespace, cwd: Path) -> int:
    if getattr(args, "verify_batch_command", "") != "clear":
        _ = sys.stderr.write("agent-ops verify-batch: unknown command\n")
        return 2
    repo = _path(getattr(args, "repo", None) or cwd, cwd)
    return verification_full.cmd_clear_stale_batch(repo)


def cmd_verify(args: argparse.Namespace, cwd: Path) -> int:
    repo = _path(getattr(args, "repo", None) or cwd, cwd)
    target = getattr(args, "target", None)
    if getattr(args, "full", False):
        return verification_full.cmd_full(args, repo)
    try:
        decision = classify_diff(
            repo,
            str(getattr(args, "base", None) or "HEAD~1"),
            str(getattr(args, "candidate", None) or "HEAD"),
            str(target) if target else None,
        )
    except (OSError, PolicyError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops verify: {exc}\n")
        return 2
    if getattr(args, "json_out", False):
        payload = {
            "tier": decision.tier,
            "reason": decision.reason,
            "base": decision.base,
            "target": decision.target,
            "candidate": decision.candidate,
            "policy_version": decision.policy_version,
            "recipe_digest": decision.recipe_digest,
            "commands": [list(c) for c in decision.commands],
            "selectors": list(decision.selectors),
            "changed_paths": list(decision.changed_paths),
            "docs_paths": list(decision.docs_paths),
        }
        _ = sys.stdout.write(json.dumps(payload, indent=2) + "\n")
    else:
        _ = sys.stdout.write(render_tier(decision))
    if getattr(args, "run", False):
        from agent_ops import build_monitor, dispatch_worktree_store, paths

        with build_monitor.observe_verification(
            repo, paths.state_dir(), dispatch_worktree_store.build_lifecycle
        ):
            if decision.tier == "full" and decision.commands == (("just", "ci"),):
                status = _verify_master(repo, decision.candidate)
                if status is not None:
                    return status
            return run_tier(repo, decision)
    return 0
