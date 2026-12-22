"""Find ready plan units without landed verification or current build coverage."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from agent_ops import division_plan_git, division_ready, divisions
from agent_ops.division_ready_plan_activity import Activity, dispatch_tasks, live_units
from agent_ops.gitrun import run_git

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


from agent_ops.division_plan_contract import SHA as _SHA
from agent_ops.division_plan_contract import Contract as _Contract
from agent_ops.division_plan_contract import Plan as _Plan
from agent_ops.division_plan_contract import parse_contract as _contract
from agent_ops.division_plan_contract import plan_is_open as plan_is_open
from agent_ops.division_plan_contract import plan_units as _plan_units

FINDING_PREFIX = "plan-unit-incomplete ("


_CONTRACTS: division_plan_git.BlobCache[_Contract] = division_plan_git.BlobCache()


def _uncovered_units(
    repo: Path,
    plan: str,
    evidence: Activity,
    proof: _Plan,
) -> list[str]:
    by_unit = {unit: evidence.states(plan, unit) for unit in proof.dependencies}
    landed = (
        proof.shipped
        | proof.linked
        | {unit for unit, states in by_unit.items() if "merged" in states}
    )
    return [
        unit
        for unit, needs in sorted(proof.dependencies.items())
        if unit not in proof.shipped
        and needs <= landed
        and not by_unit[unit] - {"merged"}
        and (repo, plan, unit) not in evidence.live
    ]


def _load_contracts(
    repo: Path, plans: Mapping[str, str]
) -> dict[str, _Contract | None]:
    contracts = {blob: _CONTRACTS.get(blob) for blob in set(plans.values())}
    uncached = {plan: blob for plan, blob in plans.items() if contracts[blob] is None}
    for _, blob, text in division_plan_git.iter_blob_texts(repo, uncached):
        contracts[blob] = _CONTRACTS.get_or_create(blob, lambda t=text: _contract(t))
    return contracts


def _repo_units(
    repo: Path,
    evidence: Activity,
    receipts: Mapping[str, Sequence[JsonObject]],
) -> Iterator[str]:
    if not (repo / "docs" / "plans").is_dir():
        return
    head = run_git(str(repo), "rev-parse", "HEAD")
    if head is None or not _SHA.fullmatch(head.strip()):
        return
    paths = run_git(str(repo), "ls-tree", "-rz", "-r", head.strip(), "docs/plans")
    plans = division_plan_git.plan_blobs(paths or "")
    rows = (row for plan in plans for row in receipts.get(plan, ()))
    commits = [sha for row in rows if isinstance(sha := row.get("commit"), str)]
    on_head = division_plan_git.on_head(repo, head.strip(), commits)
    contracts = _load_contracts(repo, plans)
    for plan, blob in plans.items():
        contract = contracts[blob]
        if contract is None:
            continue
        proof = _plan_units(contract, receipts.get(plan, ()), on_head)
        for unit in _uncovered_units(repo, plan, evidence, proof):
            yield f"{repo}/{plan}#{unit}"


def findings(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    agents: Sequence[JsonObject],
) -> dict[str, tuple[str, str]]:
    """Map stable unit keys to division and finding text, using landed evidence."""
    tasks = dispatch_tasks(root)
    live = live_units(agents)
    receipts: dict[str, dict[str, list[JsonObject]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in divisions.read_json_lines(root / "verification" / "receipts.jsonl"):
        receipts[str(row.get("repo"))][str(row.get("plan"))].append(row)
    found: dict[str, tuple[str, str]] = {}
    ordered = [
        (division, repo)
        for division, repos in division_ready.direct_repos_map(loaded).items()
        for repo in repos
    ]
    unique_repos = {str(repo): repo for _, repo in ordered}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            path: pool.submit(
                list,
                _repo_units(
                    repo,
                    Activity(tasks.get(repo, []), live),
                    receipts.get(path, {}),
                ),
            )
            for path, repo in unique_repos.items()
        }
        scanned = {path: future.result() for path, future in futures.items()}
        for division, repo in ordered:
            for key in scanned[str(repo)]:
                line = f"{FINDING_PREFIX}{division}): {key} has no verified shipment or open build"
                found[key] = (division, line)
    return found
