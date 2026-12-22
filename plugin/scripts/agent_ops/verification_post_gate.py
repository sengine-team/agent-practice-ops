"""Post-install acceptance gate comparing live receipts with pre-install receipts."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops.verification_link_git import resolve_commit
from agent_ops.verification_live import resolve_live_binary, verify_live
from agent_ops.verification_receipt import rows_of
from agent_ops.verification_verify import VerifyRequest

if TYPE_CHECKING:
    from collections.abc import Sequence

type GateVerdict = Literal["pass", "would-refuse", "refuse"]
type GateMode = Literal["observe", "enforce"]


@dataclass(frozen=True)
class GateDecision:
    """Decision returned by an acceptance gate; callers act on it."""

    verdict: GateVerdict
    reasons: tuple[str, ...] = ()
    receipt_ids: tuple[str, ...] = ()
    partial_plans: tuple[str, ...] = ()
    receipts: tuple[dict[str, object], ...] = ()
    deferred: tuple[str, ...] = ()  # Units only checkable after install.


def decide_gate(reasons: list[str], mode: GateMode) -> GateVerdict:
    if not reasons:
        return "pass"
    return "refuse" if mode == "enforce" else "would-refuse"


def repo_root(repo: Path) -> Path:
    done = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    out = done.stdout.strip()
    return Path(out).resolve() if done.returncode == 0 and out else repo.resolve()


def _shared_outcomes(
    unit_row: dict[str, object], keys: set[tuple[str, str]] | None = None
) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for check in rows_of(unit_row.get("checks")):
        kind = str(check.get("kind", ""))
        target = str(check.get("target", ""))
        outcome = str(check.get("outcome", ""))
        if keys is None:
            if outcome != "not-run":
                out.append((kind, target, outcome))
        elif (kind, target) in keys:
            out.append((kind, target, outcome))
    return out


def _live_targets(unit: dict[str, object]) -> list[str]:
    return [
        str(check.get("target", ""))
        for check in rows_of(unit.get("checks"))
        if check.get("kind") == "live"
    ]


def _compare_plan(
    plan: str, pre: dict[str, object], post: dict[str, object]
) -> list[str]:
    reasons: list[str] = []
    pre_units = {str(u.get("id", "")): u for u in rows_of(pre.get("units"))}
    post_units = {str(u.get("id", "")): u for u in rows_of(post.get("units"))}
    reasons.extend(
        f"unit {plan}#{uid} missing from post-install receipt"
        for uid in pre_units
        if uid not in post_units
    )
    for uid, post_u in post_units.items():
        reasons.extend(
            f"could not check {plan}#{uid}: {check.get('output')} ({check.get('target')})"
            if check.get("incomplete")
            else f"live check failed for {plan}#{uid}: {check.get('target')}"
            for check in rows_of(post_u.get("checks"))
            if check.get("kind") == "live" and check.get("outcome") != "pass"
        )
        pre_u = pre_units.get(uid)
        if pre_u is None:
            reasons.append(f"unit {plan}#{uid} missing from pre-install receipt")
            continue
        if _live_targets(pre_u) != _live_targets(post_u):
            reasons.append(f"live check targets differ for {plan}#{uid}")
        pre_shared = _shared_outcomes(pre_u)
        shared_keys = {(k, t) for k, t, _ in pre_shared}
        if pre_shared != _shared_outcomes(post_u, shared_keys):
            reasons.append(
                f"post-install mismatch for {plan}#{uid}: shared checks differed"
            )
    return reasons


def post_install_gate(
    repo: Path,
    candidate: str,
    pre_receipts: Sequence[dict[str, object]],
    *,
    mode: GateMode = "observe",
    live_binary: Path | None = None,
) -> GateDecision:
    """Verify the installed live binary matches pre-install receipts and live checks."""
    root = repo_root(repo)
    try:
        sha = resolve_commit(root, candidate)
        binary, live_sha = resolve_live_binary(live_binary)
    except ValueError as exc:
        return GateDecision(verdict=decide_gate([str(exc)], mode), reasons=(str(exc),))

    reasons: list[str] = []
    if live_sha != sha:
        reasons.append(f"live commit {live_sha[:12]} differs from candidate {sha[:12]}")
    receipt_ids: list[str] = []
    post_receipts: list[dict[str, object]] = []
    for pre in pre_receipts:
        plan = str(pre.get("plan", ""))
        try:
            post = verify_live(VerifyRequest(root, root / plan, ""), live_binary=binary)
        except (OSError, ValueError) as exc:
            reasons.append(f"cannot verify live {plan}: {exc}")
            continue
        post_receipts.append(post)
        receipt_ids.append(str(post.get("id", "")))
        if live_sha == sha:  # Another commit's receipt is evidence, not a match.
            reasons.extend(_compare_plan(plan, pre, post))

    return GateDecision(
        verdict=decide_gate(reasons, mode),
        reasons=tuple(reasons),
        receipt_ids=tuple(receipt_ids),
        receipts=tuple(post_receipts),
    )
