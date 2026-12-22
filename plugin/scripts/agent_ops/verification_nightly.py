"""Nightly ``plan verify --live`` of implemented plans, for garden to report."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.jsontypes import loads_object
from agent_ops.verification_link_store import state_root
from agent_ops.verification_receipt import rows_of
from agent_ops.verification_status import IMPLEMENTED, plan_status
from agent_ops.verification_verify import NoContractError, VerifyRequest, contract_of

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path


@dataclass(frozen=True)
class Finding:
    plan: str
    unit: str
    verdict: str
    receipt: str
    commit: str

    @property
    def title(self) -> str:
        return f"plan-unit not shipped: {self.plan} unit {self.unit}"

    @property
    def summary(self) -> str:
        return (
            f"Nightly plan verify --live found unit {self.unit} of {self.plan} "
            f"{self.verdict} at commit {self.commit or 'unknown'} "
            f"(receipt {self.receipt or 'none'}). The plan stays implemented; "
            "fix forward or reopen it."
        )


def implemented_plans(repo: Path) -> list[Path]:
    """Plans under docs/plans whose status is ``implemented`` and that carry a contract."""
    found: list[Path] = []
    for path in sorted((repo / "docs" / "plans").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        if plan_status(text) != IMPLEMENTED:
            continue
        try:
            _ = contract_of(text)
        except (NoContractError, ValueError):
            continue
        found.append(path)
    return found


def reverify(
    repo: Path, verify: Callable[[VerifyRequest], dict[str, object]]
) -> list[Finding]:
    """Run ``verify`` live on each implemented plan; list every non-shipped unit."""
    findings: list[Finding] = []
    for path in implemented_plans(repo):
        plan = path.relative_to(repo).as_posix()
        try:
            receipt = verify(VerifyRequest(repo, path, ""))
        except Exception as exc:  # One plan failing must not stop the sweep.
            logging.getLogger(__name__).exception(
                "Nightly verification failed for %s", path
            )
            findings.append(Finding(plan, "*", f"error: {exc}", "", ""))
            continue
        findings.extend(
            Finding(
                plan,
                str(row.get("id")),
                str(row.get("verdict")),
                str(receipt.get("id")),
                str(receipt.get("commit")),
            )
            for row in rows_of(receipt.get("units"))
            if row.get("verdict") != "shipped"
        )
    return findings


def _stamp() -> Path:
    return state_root() / "verification" / "garden-reverify.json"


def _stamps() -> dict[str, object]:
    try:
        return dict(loads_object(_stamp().read_text(encoding="utf-8")) or {})
    except OSError:
        return {}


def due_today(repos: Iterable[Path], day: str) -> list[Path]:
    """Repos not yet re-verified cleanly on ``day``."""
    done = _stamps()
    return [repo for repo in repos if done.get(str(repo.resolve())) != day]


def stamp_done(repos: Iterable[Path], day: str) -> None:
    """Record that each repo re-verified cleanly on ``day``."""
    path, done = _stamp(), _stamps()
    done.update({str(repo.resolve()): day for repo in repos})
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(json.dumps(done, sort_keys=True) + "\n", encoding="utf-8")
