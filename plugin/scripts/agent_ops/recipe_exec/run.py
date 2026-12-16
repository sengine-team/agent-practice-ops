"""Run one claimed recipe, or escalate it, without launching a worker pane."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from agent_ops.recipe_exec.invoke import stop_recorded, write_observation
from agent_ops.recipe_exec.store import claim_one, mark_escalated, mark_passed
from agent_ops.recipe_runner.core import (
    Escalation,
    GateBrief,
    Recipe,
    check_checkout,
    format_result,
)

if TYPE_CHECKING:
    from agent_ops.recipe_exec.records import Claim, Record


class Checkout(Protocol):
    def observe(self, repo: str) -> tuple[str, str]: ...


class Invoker(Protocol):
    def run(
        self,
        argv: tuple[str, ...],
        *,
        cwd: str,
        timeout_s: float,
        log_path: str,
    ) -> int | None: ...


class Reporter(Protocol):
    def gate(self, record: Record, brief: GateBrief) -> str: ...

    def escalate(self, record: Record, escalation: Escalation) -> str: ...


@dataclass(frozen=True)
class Services:
    checkout: Checkout
    process: Invoker
    reporter: Reporter


def execute_queued(
    services: Services,
    *,
    now: float,
    limit: int | None,
    recipe_id: str | None,
    isolate: bool,
) -> tuple[str, ...]:
    """Claim and finish due recipes. One id or a limit stops the pass early."""
    lines: list[str] = []
    tried: set[str] = set()
    left = limit
    while _pending(left):
        claimed = claim_one(now, recipe_id=recipe_id, skip=tried)
        if claimed is None:
            break
        tried.add(claimed.record.id)
        lines.append(_finish_one(claimed, services, isolate=isolate))
        if recipe_id is not None:
            break
        left = _rest(left)
    return tuple(lines)


def finish(claim: Claim, services: Services) -> str:
    if claim.overdue:
        return _timeout(claim.record, services.reporter)
    return _execute(claim.record, services)


def _finish_one(claim: Claim, services: Services, *, isolate: bool) -> str:
    if not isolate:
        return finish(claim, services)
    try:
        return finish(claim, services)
    except (OSError, ValueError) as exc:
        return f"recipes: {claim.record.id} {exc}"


def _execute(record: Record, services: Services) -> str:
    recipe = record.recipe()
    head, porcelain = services.checkout.observe(record.repo)
    blocked = check_checkout(
        recipe, head_sha=head, porcelain=porcelain, log_path=record.log_path
    )
    if blocked is not None:
        write_observation(record.log_path, head, porcelain)
        return _hand_off(record, blocked, services.reporter)
    code = services.process.run(
        recipe.execution_argv(),
        cwd=record.repo,
        timeout_s=record.timeout_s,
        log_path=record.log_path,
    )
    return _after(record, recipe, code, services.reporter)


def _after(record: Record, recipe: Recipe, code: int | None, reporter: Reporter) -> str:
    outcome = format_result(recipe, exit_code=code, log_path=record.log_path)
    if isinstance(outcome, GateBrief):
        brief_id = reporter.gate(record, outcome)
        mark_passed(record.id, brief_id)
        return f"passed {record.id} {brief_id} {outcome.title}"
    return _hand_off(record, outcome, reporter)


def _timeout(record: Record, reporter: Reporter) -> str:
    stop_recorded(record.log_path)
    outcome = format_result(record.recipe(), exit_code=None, log_path=record.log_path)
    if isinstance(outcome, GateBrief):
        raise ValueError("a missing exit code must escalate")
    return _hand_off(record, outcome, reporter)


def _hand_off(record: Record, escalation: Escalation, reporter: Reporter) -> str:
    dispatch_id = reporter.escalate(record, escalation)
    mark_escalated(record.id, dispatch_id)
    return f"escalated {record.id} {dispatch_id} {escalation.reason}"


def _pending(left: int | None) -> bool:
    return left is None or left > 0


def _rest(left: int | None) -> int | None:
    if left is None:
        return None
    return left - 1
