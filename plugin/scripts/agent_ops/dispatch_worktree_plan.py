"""Pre-merge plan-unit gate for build dispatch worktrees."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, config, merge_hold_gate, runs, verification_gates
from agent_ops.dispatch_worktree_codec import parse_plan_links as parse_plan_links

if TYPE_CHECKING:
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult


def plan_link_pairs(
    plans: tuple[str, ...], units: tuple[str, ...]
) -> tuple[tuple[str, str], ...]:
    """Normalize repeatable ``--plan`` and ``--unit`` values into pairs."""
    cp = [p.strip() for p in plans if p.strip()]
    cu = [u.strip() for u in units if u.strip()]
    if not cp and not cu:
        return ()
    if not cp or not cu:
        raise ValueError("--plan and --unit must be provided together")
    if len(cp) == 1:
        return tuple((cp[0], u) for u in dict.fromkeys(cu))
    if len(cp) == len(cu):
        return tuple(dict.fromkeys(zip(cp, cu, strict=True)))
    raise ValueError("pair each --plan with a --unit or pass one --plan")


def plan_claims(rec: DispatchWorktree) -> tuple[verification_gates.PlanClaim, ...]:
    if not rec.plan_links:
        return ()
    return verification_gates.parse_claims(
        [p for p, _ in rec.plan_links], [u for _, u in rec.plan_links]
    )


def plan_unit_refusal(
    rec: DispatchWorktree, oid: str, state_dir: Path | None
) -> IntegrateResult | None:
    """Run the pre-merge plan-unit gate for a dispatch with plan links."""
    claims = plan_claims(rec)
    if not claims:
        return None
    found = (
        h
        for h in merge_hold_gate.load_holds(state_dir)
        if (h.key, h.reason, h.source) == (rec.dispatch_id, "plan-unit", "plan-unit")
    )
    # A tier correction leaves the released original ahead of its open replacement.
    existing = min(found, key=lambda h: h.released is not None, default=None)
    if existing is not None and existing.released is not None:
        return None
    mode = config.load_config().mode("plan-unit")
    decision = verification_gates.pre_merge_gate(Path(rec.repo), oid, claims, mode=mode)
    if decision.verdict == "pass":
        return None
    if decision.verdict == "would-refuse":
        runs.log_event(
            "plan-unit-would-refuse",
            dispatch=rec.dispatch_id,
            receipt=decision.receipt_id,
            detail=decision.detail,
        )
        _ = briefs.add_brief(
            briefs.BriefInput(
                rec.division,
                f"plan-unit observe: {rec.dispatch_id}",
                decision.detail,
                "info",
                Path(rec.repo).name,
                rec.dispatch_id,
            ),
            state_dir=state_dir,
        )
        return None
    hold = (
        merge_hold_gate.add_hold(
            merge_hold_gate.new_hold(
                rec.dispatch_id,
                "plan-unit",
                "lead",
                source="plan-unit",
                detail=decision.detail,
            ),
            state_dir=state_dir,
        )
        if existing is None
        else merge_hold_gate.note_detail(existing, decision.detail, state_dir=state_dir)
    )
    return rec.result("pending", hold.describe(), brief_id=hold.id)
