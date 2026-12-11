"""Shared Herdr state-gated pointer wake transport."""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from agent_ops import prompts
from agent_ops.commands import CommandResult, Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.wake_scan import (
    STUCK_HANDOFF_SECONDS as STUCK_HANDOFF_SECONDS,
)
from agent_ops.wake_scan import (
    obsolete_decision_receipts as obsolete_decision_receipts,
)
from agent_ops.wake_scan import (
    resolve_state_dir as resolve_state_dir,
)
from agent_ops.wake_scan import (
    scan_stuck_handoffs as scan_stuck_handoffs,
)
from agent_ops.wake_scan import (
    stuck_handoff_findings as stuck_handoff_findings,
)

type WakeOutcome = Literal[
    "prompted", "started", "deferred", "blocked", "sleeping", "failed"
]

_IDLE_STATUSES: frozenset[str] = frozenset({"idle", "done"})
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


class WakeTransport(Protocol):
    """Thin transport boundary so Herdr CLI or Collie HTTP can back wakes."""

    def list_agents(self) -> list[JsonObject] | None:
        """Return live agent rows, or None when the transport query failed."""
        ...

    def start_oversee(self, division: str | None) -> CommandResult:
        """Start general ``oversee`` or ``oversee <division>``."""
        ...

    def prompt_agent(self, agent: str, pointer: str) -> CommandResult:
        """Send a single-line pointer prompt to a live idle agent."""
        ...


@dataclass(frozen=True)
class WakeOptions:
    """Optional transport and state-directory overrides for ``wake_agent``."""

    state_dir: Path | None = None
    transport: WakeTransport | None = None
    herdr: Runner | None = None
    ops_runner: Runner | None = None
    prompt_slot: str = ""


@dataclass(frozen=True)
class WakeResult:
    """Outcome of one state-gated wake attempt."""

    outcome: WakeOutcome
    agent: str
    status: str = ""
    prompt_path: Path | None = None
    detail: str = ""


class HerdrWakeTransport:
    """Default local Herdr + ``agent-ops`` CLI implementation of ``WakeTransport``."""

    def __init__(
        self,
        *,
        herdr: Runner | None = None,
        ops_runner: Runner | None = None,
    ) -> None:
        self._herdr: Runner = make_runner("herdr") if herdr is None else herdr
        self._ops: Runner = (
            make_runner("agent-ops") if ops_runner is None else ops_runner
        )

    def list_agents(self) -> list[JsonObject] | None:
        res = self._herdr(["agent", "list"])
        if res.returncode != 0:
            return None
        parsed = loads_object(res.stdout)
        result = parsed.get("result") if parsed is not None else None
        rows = result.get("agents") if isinstance(result, JsonObject) else None
        return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []

    def start_oversee(self, division: str | None) -> CommandResult:
        return self._ops(["oversee", division] if division else ["oversee"])

    def prompt_agent(self, agent: str, pointer: str) -> CommandResult:
        return self._herdr(["agent", "prompt", agent, pointer])


def _write_wake_file(target_agent: str, body: str, cfg: WakeOptions) -> Path:
    folder = resolve_state_dir(cfg.state_dir) / "prompts"
    folder.mkdir(parents=True, exist_ok=True)
    slug = _SLUG_RE.sub("-", target_agent.lower()).strip("-") or "agent"
    slot = _SLUG_RE.sub("-", cfg.prompt_slot).strip("-")
    filename = f"wake-{slug}-{slot}" if slot else f"wake-{slug}"
    dest = folder / f"{filename}.md"
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=folder, prefix=".wake-", suffix=".tmp", delete=False
    ) as tmp:
        tmp_path = Path(tmp.name)
        _ = tmp.write(body.rstrip() + "\n")
    _ = tmp_path.replace(dest)
    return dest


def _err_detail(res: CommandResult) -> str:
    return (res.stderr or res.stdout).strip() or f"exit {res.returncode}"


def _wake_live(
    target_agent: str,
    body: str,
    row: JsonObject,
    cfg: WakeOptions,
    transport: WakeTransport,
) -> WakeResult:
    raw_status = row.get("agent_status")
    status = raw_status.strip().lower() if isinstance(raw_status, str) else ""
    if status in _IDLE_STATUSES:
        if prompts.leader_handoff_ready(target_agent, state_dir=cfg.state_dir):
            return WakeResult("deferred", target_agent, status, detail="handoff ready")
        prompt_file = _write_wake_file(target_agent, body, cfg)
        sent = transport.prompt_agent(
            target_agent, f"Read {prompt_file} and follow it."
        )
        if sent.returncode == 0:
            return WakeResult("prompted", target_agent, status, prompt_file)
        return WakeResult(
            "failed", target_agent, status, prompt_file, _err_detail(sent)
        )
    outcome: WakeOutcome = "blocked" if status == "blocked" else "deferred"
    return WakeResult(outcome, target_agent, status=status)


def _leader_alias(target: str, candidate: object) -> bool:
    if not isinstance(candidate, str):
        return False
    if target == "oversee":
        return candidate.startswith("oversee-")
    base, _, suffix = candidate.rpartition("-")
    return (
        target.startswith("ovr-")
        and base == target[:27]
        and len(suffix) == 4
        and suffix.isdecimal()
    )


def wake_agent(
    target_agent: str,
    body: str,
    *,
    division: str | None = None,
    wake_if_sleeping: bool = True,
    opts: WakeOptions | None = None,
) -> WakeResult:
    """Deliver ``body`` to ``target_agent`` using state-gated Herdr pointer wake."""
    cfg = WakeOptions() if opts is None else opts
    xport = cfg.transport or HerdrWakeTransport(
        herdr=cfg.herdr, ops_runner=cfg.ops_runner
    )
    agents = xport.list_agents()
    if agents is None:
        return WakeResult("failed", target_agent, detail="herdr agent list failed")
    match = next((row for row in agents if row.get("name") == target_agent), None)
    if match is None:
        aliases = [
            row for row in agents if _leader_alias(target_agent, row.get("name"))
        ]
        if len(aliases) > 1:
            return WakeResult(
                "deferred", target_agent, detail="leader rotation in progress"
            )
        if aliases:
            match = aliases[0]
    if match is not None:
        return _wake_live(str(match["name"]), body, match, cfg, xport)
    if not wake_if_sleeping:
        return WakeResult("sleeping", target_agent)
    started = xport.start_oversee(division)
    if started.returncode == 0:
        return WakeResult("started", target_agent)
    return WakeResult("failed", target_agent, detail=_err_detail(started))
