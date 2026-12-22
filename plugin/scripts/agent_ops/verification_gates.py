"""Pre-merge, pre-install, and post-install gates over verification receipts."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops.verification_contract import parse_contract
from agent_ops.verification_link_git import resolve_commit
from agent_ops.verification_live import installed_verdicts
from agent_ops.verification_markdown import contract_section
from agent_ops.verification_merge_gate import (
    MergeGateDecision,
    PlanClaim,
    parse_claims,
    pre_merge_gate,
    record_landed_links,
)
from agent_ops.verification_post_gate import (
    GateDecision,
    GateMode,
    GateVerdict,
    decide_gate,
    post_install_gate,
    repo_root,
)
from agent_ops.verification_receipt import SHIPPED_BEFORE, rows_of
from agent_ops.verification_scratch import Limits
from agent_ops.verification_verify import VerifyRequest, origin_state, verify_sha

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "GateDecision",
    "GateMode",
    "GateVerdict",
    "MergeGateDecision",
    "PlanClaim",
    "discover_contract_plans",
    "parse_claims",
    "post_install_gate",
    "pre_install_gate",
    "pre_merge_gate",
    "record_landed_links",
]


def _git(repo: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout


def discover_contract_plans(repo: Path, sha: str) -> tuple[str, ...]:
    """Return sorted repo-relative docs/plans and docs/features files with a contract."""
    root = repo_root(repo)
    code, out = _git(
        root, "ls-tree", "-r", "--name-only", sha, "--", "docs/plans", "docs/features"
    )
    if code != 0:
        raise ValueError(f"cannot list plans at {sha[:12]}")
    found: list[str] = []
    for rel in sorted(line.strip() for line in out.splitlines() if line.strip()):
        if not rel.endswith(".md"):
            continue
        ok, text = _git(root, "show", f"{sha}:{rel}")
        if ok != 0:
            raise ValueError(f"cannot read {rel} at {sha[:12]}")
        try:
            declared = contract_section(text)[0] is not None
        except ValueError:
            declared = True  # Malformed: keep it so the gate reports it.
        if declared:
            found.append(rel)
    return tuple(found)


def _origin_reasons(root: Path, sha: str) -> list[str]:
    on_origin, origin_sha = origin_state(root, sha)
    if on_origin is True:
        return []
    if on_origin == "unknown":
        return ["git fetch origin failed; cannot verify candidate on origin"]
    return [f"candidate {sha[:12]} is not reachable from origin ({origin_sha[:12]})"]


@dataclass(frozen=True)
class _PlanCheck:
    receipt: dict[str, object] | None = None
    reasons: tuple[str, ...] = ()
    incomplete: bool = True
    deferred: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()  # Printed, never a reason to refuse.


_LATER_KINDS = frozenset({"manual", "live"})


def _only_checkable_later(row: dict[str, object]) -> bool:
    checks = rows_of(row.get("checks"))
    return (
        row.get("verdict") == "not-run"
        and bool(checks)
        and all(check.get("kind") in _LATER_KINDS for check in checks)
    )


def _stopped(row: dict[str, object]) -> str:
    return "; ".join(
        f"{check.get('output')} ({check.get('target')})"
        for check in rows_of(row.get("checks"))
        if check.get("incomplete")
    )


def _judge_units(
    plan: str,
    receipt: dict[str, object],
    live_prev: dict[str, str],
    delivered: bool,
) -> _PlanCheck:
    reasons: list[str] = []
    deferred: list[str] = []
    warnings: list[str] = []
    # A time limit on a plan this install does not deliver is only worth a warning.
    on_timeout = reasons if delivered else warnings
    incomplete = False
    for row in rows_of(receipt.get("units")):
        uid = str(row.get("id", ""))
        said = str(row.get("verdict", ""))
        if said == "unchecked":
            incomplete = True
            on_timeout.append(f"could not check {plan}#{uid}: {_stopped(row)}")
            continue
        if live_prev.get(uid) in SHIPPED_BEFORE and said not in ("shipped", "not-run"):
            reasons.append(
                f"regressed unit {plan}#{uid}: was shipped on live, now {said}"
            )
        if said == "shipped":
            continue
        if delivered and _only_checkable_later(row):
            deferred.append(f"{plan}#{uid}")
            continue
        incomplete = True
        if delivered:
            reasons.append(f"delivered plan {plan} is incomplete (unit {uid}: {said})")
    # The post-install gate compares with these, not with a refused try's receipt.
    carried = {**receipt, "live_verdicts": live_prev}
    return _PlanCheck(
        carried, tuple(reasons), incomplete, tuple(deferred), tuple(warnings)
    )


def _check_plan_pre(
    request: VerifyRequest, plan: str, text: str, delivered: bool
) -> _PlanCheck:
    try:
        live_prev, unproven = installed_verdicts(request.repo, plan)
    except (OSError, ValueError) as exc:
        return _PlanCheck(reasons=(f"could not check {plan}: {exc}",))
    try:
        _ = parse_contract(text)
    except ValueError as exc:
        return _PlanCheck(reasons=(f"malformed contract in {plan}: {exc}",))
    try:
        receipt = verify_sha(request)
    except (OSError, ValueError) as exc:
        return _PlanCheck(reasons=(f"cannot verify {plan}: {exc}",))
    checked = _judge_units(plan, receipt, live_prev, delivered)
    if not unproven:
        return checked
    return replace(checked, warnings=(unproven, *checked.warnings))


def pre_install_gate(
    repo: Path,
    candidate: str,
    delivers: tuple[str, ...] | None,
    *,
    mode: GateMode = "observe",
    limits: Limits | None = None,
) -> GateDecision:
    """Verify origin reachability, non-regression against live, and delivered plans."""
    root = repo_root(repo)
    try:
        sha = resolve_commit(root, candidate)
        plans = discover_contract_plans(root, sha)
    except (OSError, ValueError) as exc:
        reason = f"cannot read candidate {candidate}: {exc}"
        return GateDecision(decide_gate([reason], mode), (reason,))
    reasons = _origin_reasons(root, sha)
    if delivers is None:
        reasons.append("missing --delivers <plan> (or --delivers none)")

    delivered_set = set(delivers or ())
    reasons.extend(
        f"delivered plan has no contract: {item}"
        for item in delivered_set
        if item not in set(plans)
    )

    receipt_ids: list[str] = []
    partial_plans: list[str] = []
    receipts: list[dict[str, object]] = []
    deferred: list[str] = []
    warnings: list[str] = []
    for plan in plans:
        _, text = _git(root, "show", f"{sha}:{plan}")
        request = VerifyRequest(root, root / plan, sha, limits=limits or Limits())
        checked = _check_plan_pre(request, plan, text, plan in delivered_set)
        if checked.receipt is not None:
            delivered = plan in delivered_set
            receipts.append({**checked.receipt, "delivered": delivered})
            receipt_ids.append(str(checked.receipt.get("id", "")))
        reasons.extend(checked.reasons)
        deferred.extend(checked.deferred)
        warnings.extend(checked.warnings)
        if checked.incomplete:
            partial_plans.append(plan)

    return GateDecision(
        verdict=decide_gate(reasons, mode),
        reasons=tuple(reasons),
        receipt_ids=tuple(receipt_ids),
        partial_plans=tuple(partial_plans),
        receipts=tuple(receipts),
        deferred=tuple(deferred),
        warnings=tuple(warnings),
    )
