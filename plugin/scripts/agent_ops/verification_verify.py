"""`plan verify --sha|--live`: run a plan's contract and record a receipt."""

from __future__ import annotations

import hashlib
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops.divisions import make_id
from agent_ops.verification_contract import UnitContract, parse_contract
from agent_ops.verification_link_git import (
    Resolved,
    common_dir,
    repository_ids,
    resolve_commit,
    resolve_links,
)
from agent_ops.verification_links import active_links, merged_record_links
from agent_ops.verification_markdown import contract_section
from agent_ops.verification_receipt import (
    FAILING,
    SHIPPED_BEFORE,
    append_receipt,
    check_row,
    last_verdicts,
    receipts_for,
    rows_of,
    verdict,
)
from agent_ops.verification_run import run_checks
from agent_ops.verification_scratch import Limits, scratch_checkout

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.verification_link_store import Link


class NoContractError(ValueError):
    """The plan has no acceptance contract."""


@dataclass(frozen=True)
class VerifyRequest:
    repo: Path
    plan: Path
    sha: str
    contract: Path | None = None
    units: tuple[str, ...] = ()
    provisional_units: tuple[str, ...] = ()
    limits: Limits = field(default_factory=Limits)


def _git(repo: Path, *args: str, timeout: float = 120) -> tuple[int, str]:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, ""
    return done.returncode, done.stdout.strip()


def origin_state(repo: Path, sha: str) -> tuple[bool | str, str]:
    """Whether sha is on origin's default branch after a fetch; unknown on failure."""
    if _git(repo, "fetch", "--quiet", "origin")[0] != 0:
        return "unknown", ""
    code, head = _git(repo, "rev-parse", "--abbrev-ref", "origin/HEAD")
    branch = head if code == 0 and head else "origin/master"
    code, origin_sha = _git(repo, "rev-parse", "--verify", f"{branch}^{{commit}}")
    if code != 0:
        return "unknown", ""
    reached = _git(repo, "merge-base", "--is-ancestor", sha, origin_sha)[0] == 0
    return reached, origin_sha


def _relative_plan(root: Path, plan: Path) -> str:
    try:
        return plan.resolve().relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError(f"plan is outside the repository: {plan}") from exc


def contract_of(text: str) -> tuple[tuple[UnitContract, ...], str]:
    units = parse_contract(text)
    block = contract_section(text)[0]
    if units is None or block is None:
        raise NoContractError("no-contract")
    return units, hashlib.sha256(block.encode()).hexdigest()


def _links_by_unit(
    root: Path, plan: str, sha: str
) -> dict[str, tuple[LinkEvidence, ...]]:
    """Load and resolve this plan's ledger links once per verification run."""
    common_dirs: dict[Path, str] = {}

    def common(path: Path) -> str:
        resolved = path.resolve()
        if resolved not in common_dirs:
            common_dirs[resolved] = common_dir(resolved)
        return common_dirs[resolved]

    home = common(root)
    selected = tuple(
        link
        for link in active_links()
        if link.plan == plan and common(Path(link.repo)) == home
    )
    grouped: dict[str, list[Link]] = {}
    for link in selected:
        grouped.setdefault(link.unit, []).append(link)
    resolved = resolve_links(selected, root, sha)
    evidence = {
        unit: [LinkEvidence(link, resolved[link.id]) for link in links]
        for unit, links in grouped.items()
    }
    for link in merged_record_links(root, plan, sha):
        landed = Resolved(link.commit, link.commit, "merged dispatch record")
        evidence.setdefault(link.unit, []).append(LinkEvidence(link, landed))
    return {unit: tuple(items) for unit, items in evidence.items()}


@dataclass(frozen=True)
class LinkEvidence:
    """One ledger row and the target-specific result reused by its plan unit."""

    link: Link
    resolved: Resolved


def _unit_links(
    evidence: Mapping[str, Sequence[LinkEvidence]],
    unit: str,
    sha: str,
    *,
    provisional: bool = False,
) -> tuple[bool, list[dict[str, object]]]:
    rows: list[dict[str, object]] = []
    if provisional:
        rows.append(
            {
                "id": "provisional",
                "commit": sha,
                "resolved": sha,
                "reason": "provisional",
            }
        )
    for item in evidence.get(unit, ()):
        link = item.link
        resolved = item.resolved
        rows.append(
            {
                "id": link.id,
                "commit": link.commit,
                "resolved": resolved.sha,
                "reason": resolved.reason,
            }
        )
    return any(row["resolved"] for row in rows), rows


def verify_commit(
    request: VerifyRequest,
    sha: str,
    mode: Literal["sha", "live"],
    *,
    live_binary: Path | None = None,
    now: float | None = None,
) -> dict[str, object]:
    """Check out the commit, run its contract, append and return the receipt."""
    root = Path(
        _git(request.repo, "rev-parse", "--show-toplevel")[1] or request.repo
    ).resolve()
    plan = _relative_plan(root, request.plan)
    resolved_sha = resolve_commit(root, sha)
    started = time.time() if now is None else now
    on_origin, origin_sha = origin_state(root, resolved_sha)
    previous = last_verdicts(receipts_for(str(root), plan, repository_ids))
    with scratch_checkout(root, resolved_sha) as scratch:
        source = request.contract or scratch.checkout / plan
        units, digest = contract_of(source.read_text(encoding="utf-8"))
        unknown = set(request.units) - {u.id for u in units}
        if unknown:
            raise ValueError(f"unknown unit: {', '.join(sorted(unknown))}")
        chosen = tuple(u for u in units if not request.units or u.id in request.units)
        results = run_checks(chosen, scratch, request.limits, live_binary=live_binary)
    link_evidence = _links_by_unit(root, plan, resolved_sha)
    rows: list[dict[str, object]] = []
    for unit in chosen:
        linked, links = _unit_links(
            link_evidence,
            unit.id,
            resolved_sha,
            provisional=unit.id in request.provisional_units,
        )
        said = verdict(
            results[unit.id],
            linked=linked,
            previously_shipped=previous.get(unit.id) in SHIPPED_BEFORE,
        )
        rows.append(
            {
                "id": unit.id,
                "verdict": said,
                "checks": [check_row(r) for r in results[unit.id]],
                "links": links,
                "note": "" if linked else "no ledger link resolves to this commit",
            }
        )
    receipt: dict[str, object] = {
        "id": make_id("v", started),
        "repo": str(root),
        "repository": repository_ids(root),
        "plan": plan,
        "contract_source": str(request.contract) if request.contract else "plan",
        "contract_sha256": digest,
        "mode": mode,
        "commit": resolved_sha,
        "on_origin": on_origin,
        "origin_sha": origin_sha,
        "limited_to": list(request.units),
        "units": rows,
        "started": started,
        "ended": time.time(),
    }
    append_receipt(receipt)
    return receipt


def verify_sha(
    request: VerifyRequest, *, now: float | None = None
) -> dict[str, object]:
    """Check out the commit, run its contract, append and return the receipt."""
    return verify_commit(request, request.sha, "sha", now=now)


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
