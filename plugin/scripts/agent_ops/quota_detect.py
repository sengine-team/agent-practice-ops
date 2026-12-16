"""Engine detection and model/effort CLI flag helpers for ``quota_select``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from agent_ops import host_pin
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import CommandResult, Runner

Kind = Literal["claude", "codex", "grok", "agy"]
KINDS: tuple[Kind, ...] = ("claude", "codex", "grok", "agy")
OVERSEE_AGY_MODEL = "gemini-4-neon-low"
DIVISION_AGY_MODEL = "gemini-4-neon-low"
WORKER_AGY_MODEL = host_pin.DEFAULT_AGY_MODEL
AGY_WORKER_ROLES = frozenset({"build", "garden"})
DEFAULT_CODEX_MODEL = "gpt-6.2-sol"
DEFAULT_CODEX_EFFORT = "medium"
DEFAULT_GROK_MODEL = "grok-4.7"
DEFAULT_GROK_EFFORT = "high"

_ENV_KINDS: tuple[tuple[str, Kind], ...] = (
    ("CLAUDE_CODE_SESSION_ID", "claude"),
    ("CLAUDECODE", "claude"),
    ("CODEX_THREAD_ID", "codex"),
    ("CODEX_SANDBOX", "codex"),
    ("ANTIGRAVITY_AGENT", "agy"),
    ("ANTIGRAVITY_CONVERSATION_ID", "agy"),
    ("GROK_SESSION_ID", "grok"),
    ("GROK_CLI", "grok"),
)


def parse_kind(raw: object) -> Kind | None:
    """Return a valid host kind if ``raw`` matches one of ``KINDS``, else None."""
    return next((kind for kind in KINDS if raw == kind), None)


def oversee_host(
    role: str, explicit_kind: str | None = None
) -> tuple[Kind, tuple[str, ...]]:
    explicit = parse_kind(explicit_kind)
    if explicit is not None:
        return explicit, model_args_for(explicit, role=role)
    pin_kind, pin_model = host_pin.read_pin("desks")
    kind: Kind = pin_kind or "agy"
    return kind, model_args_for(kind, pin_model or None, role=role)


def model_args_for(
    kind: str,
    model: str | None = None,
    effort: str = "",
    *,
    role: str = "build",
    hints: tuple[str, str] = ("", ""),
) -> tuple[str, ...]:
    """Build native model and effort CLI flags for ``kind``."""
    if kind == "agy":
        return host_pin.agy_model_args(
            model, effort, hints=hints, worker=role in AGY_WORKER_ROLES
        )
    if kind == "codex":
        return (
            "-m",
            model or DEFAULT_CODEX_MODEL,
            "-c",
            f"model_reasoning_effort={effort or DEFAULT_CODEX_EFFORT}",
        )
    effort_flag = "--effort"
    if kind == "grok":
        model = model or DEFAULT_GROK_MODEL
        if model == DEFAULT_GROK_MODEL:
            effort = effort or DEFAULT_GROK_EFFORT
        effort_flag = "--reasoning-effort"
    args = ["--model", model] if model else []
    if effort:
        args.extend([effort_flag, effort])
    return tuple(args)


def _herdr_overseer_kind(
    herdr: Runner, pane_id: str, division_agent: str
) -> Kind | None:
    res = herdr(["agent", "list"])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    result = data.get("result") if data is not None else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    agents = [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []
    by_pane = {
        str(r.get("pane_id")): r.get("agent") for r in agents if r.get("pane_id")
    }
    by_name = {str(r.get("name")): r.get("agent") for r in agents if r.get("name")}
    candidates = (
        by_pane.get(pane_id) if pane_id else None,
        by_name.get(division_agent) if division_agent else None,
        by_name.get("oversee"),
    )
    return next((k for raw in candidates if (k := parse_kind(raw)) is not None), None)


def detect_overseer_kind(
    environ: Mapping[str, str] | None = None,
    herdr: Runner | None = None,
    *,
    division_agent: str = "",
) -> Kind | None:
    """Return the host kind of the calling session or live overseer, or None."""
    if environ is not None:
        for key, kind in _ENV_KINDS:
            if (environ.get(key) or "").strip():
                return kind
    if herdr is None:
        return None
    pane_id = (environ.get("HERDR_PANE_ID") or "").strip() if environ else ""
    return _herdr_overseer_kind(herdr, pane_id, division_agent)


def stale_hint_flags(result: CommandResult, strength: str, effort: str) -> bool:
    text = result.stderr.casefold()
    named = (strength and "--strength" in text) or (effort and "--effort" in text)
    rejected = "unrecognized" in text or "unknown option" in text
    return result.returncode != 0 and bool(named) and rejected
