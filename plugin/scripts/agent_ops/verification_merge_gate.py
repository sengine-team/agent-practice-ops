"""Pre-merge gate: verify claimed plan units and record landed links."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.verification_links import Link, LinkDraft, active_links, add_links
from agent_ops.verification_receipt import FAILING, rows_of
from agent_ops.verification_scratch import Limits
from agent_ops.verification_verify import NoContractError, VerifyRequest, verify_sha

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.verification_post_gate import GateMode, GateVerdict


@dataclass(frozen=True)
class PlanClaim:
    """One plan and the unit IDs a dispatch or run unit claims to implement."""

    plan: str
    units: tuple[str, ...]


@dataclass(frozen=True)
class MergeGateDecision:
    """Pure decision returned by the pre-merge gate; callers act on it."""

    verdict: GateVerdict
    receipt_id: str = ""
    reasons: tuple[str, ...] = ()
    detail: str = ""


def parse_claims(plans: Sequence[str], units: Sequence[str]) -> tuple[PlanClaim, ...]:
    """Pair repeatable ``--plan`` and ``--unit`` flags into normalized claims."""
    clean_plans = [p.strip() for p in plans if p.strip()]
    clean_units = [u.strip() for u in units if u.strip()]
    if not clean_plans and not clean_units:
        return ()
    if not clean_plans or not clean_units:
        raise ValueError("--plan and --unit must be provided together")
    grouped: dict[str, list[str]] = {}
    if len(clean_plans) == 1:
        grouped[clean_plans[0]] = list(dict.fromkeys(clean_units))
    elif len(clean_plans) == len(clean_units):
        for plan, unit in zip(clean_plans, clean_units, strict=True):
            bucket = grouped.setdefault(plan, [])
            if unit not in bucket:
                bucket.append(unit)
    else:
        raise ValueError(
            "pass one --plan with one or more --unit flags, or pair each --plan with a --unit"
        )
    return tuple(PlanClaim(plan, tuple(ids)) for plan, ids in grouped.items())


def _failing_checks(row: dict[str, object]) -> list[str]:
    names: list[str] = []
    for check in rows_of(row.get("checks")):
        if check.get("outcome") not in ("pass", "not-run"):
            label = str(check.get("target") or check.get("kind") or "check")
            names.append(label)
    return names


def _verify_claim(
    repo: Path, sha: str, claim: PlanClaim, limits: Limits
) -> tuple[str, list[str]]:
    if not claim.units:
        return "", []
    req = VerifyRequest(
        repo=repo,
        plan=repo / claim.plan,
        sha=sha,
        units=claim.units,
        provisional_units=claim.units,
        limits=limits,
    )
    try:
        receipt = verify_sha(req)
    except NoContractError:
        # Most plans declare no contract: there is nothing to prove for them.
        return "", []
    except (OSError, ValueError) as exc:
        # No result is not a pass: the claim stays unproven.
        return "", [f"cannot verify {claim.plan}: {exc}"]
    rid = str(receipt.get("id") or "")
    reasons: list[str] = []
    for row in rows_of(receipt.get("units")):
        said = str(row.get("verdict") or "")
        if said in FAILING:
            uid = str(row.get("id") or "")
            failed = _failing_checks(row)
            checks_text = ", ".join(failed) if failed else "no passing checks"
            reasons.append(f"unit {uid} ({said}): {checks_text} [receipt {rid}]")
    return rid, reasons


def pre_merge_gate(
    repo: Path,
    sha: str,
    claims: Sequence[PlanClaim],
    *,
    mode: GateMode = "observe",
    limits: Limits | None = None,
) -> MergeGateDecision:
    """Verify claimed plan units at ``sha`` using provisional links."""
    if not claims:
        return MergeGateDecision("pass")
    reasons: list[str] = []
    last_receipt = ""
    effective_limits = Limits() if limits is None else limits
    for claim in claims:
        rid, claim_reasons = _verify_claim(repo, sha, claim, effective_limits)
        last_receipt = rid or last_receipt
        reasons.extend(claim_reasons)
    if not reasons:
        return MergeGateDecision("pass", receipt_id=last_receipt)
    verdict: GateVerdict = "refuse" if mode == "enforce" else "would-refuse"
    return MergeGateDecision(
        verdict,
        receipt_id=last_receipt,
        reasons=tuple(reasons),
        detail="; ".join(reasons),
    )


def record_landed_links(
    repo: Path,
    commit: str,
    claims: Sequence[PlanClaim],
    dispatch_id: str,
    recorded_by: str,
) -> tuple[Link, ...]:
    """Record landed commit-to-unit links in the verification ledger."""
    root = str(repo.resolve())
    present = {
        (link.plan, link.unit)
        for link in active_links()
        if (link.repo, link.commit, link.dispatch, link.recorded_by)
        == (root, commit, dispatch_id, recorded_by)
    }
    created: list[Link] = []
    for claim in claims:
        for unit_id in claim.units:
            if (claim.plan, unit_id) in present:
                continue
            present.add((claim.plan, unit_id))
            created.extend(
                add_links(
                    LinkDraft(
                        repo=repo,
                        commits=(commit,),
                        plan=claim.plan,
                        unit=unit_id,
                        dispatch=dispatch_id,
                        recorded_by=recorded_by,
                    )
                )
            )
    return tuple(created)
