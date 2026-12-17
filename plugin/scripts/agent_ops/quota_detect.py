"""Engine detection and model/effort CLI flag helpers for ``quota_select``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import host_pin
from agent_ops.host_pin import KINDS as KINDS
from agent_ops.host_pin import Kind as Kind
from agent_ops.host_pin import parse_kind as parse_kind
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import CommandResult, Runner

OVERSEE_AGY_MODEL = "gemini-4-neon-low"
QUOTA_SELECT_BIN = "agent-practice-quota-select"
DIVISION_AGY_MODEL = "gemini-4-neon-low"
WORKER_AGY_MODEL = host_pin.DEFAULT_AGY_MODEL
_AGY_DESK_MODELS = {
    "oversee": OVERSEE_AGY_MODEL,
    "route": DIVISION_AGY_MODEL,
    "chat": host_pin.DEFAULT_AGY_MODEL,
}
DEFAULT_CODEX_MODEL = "gpt-6.2-sol"
DEFAULT_CODEX_EFFORT = "medium"
DEFAULT_GROK_MODEL = "grok-4.7"
DEFAULT_GROK_EFFORT = "high"
WORKER_GROK_MODEL = "grok-4.7[fast=false,context=500k]"
FRONTIER_MODELS = {"codex": "gpt-6.3-astra", "claude": "claude-fable-5-2"}
_FAST_MODELS = {"codex": "gpt-6.1-terra", "claude": "claude-sonnet-5-5"}
_WORKER_MODELS = {
    "codex": DEFAULT_CODEX_MODEL,
    "claude": "claude-opus-5-5",
    "grok": WORKER_GROK_MODEL,
}
_TIER_MODELS = {
    "light": _FAST_MODELS,
    "fast": _FAST_MODELS,
    "frontier": FRONTIER_MODELS,
}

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
    worker = role not in _AGY_DESK_MODELS
    if kind == "agy":
        return (
            host_pin.agy_model_args(model, effort, hints=hints)
            if worker
            else _native_flags(kind, model or _AGY_DESK_MODELS[role], effort)
        )
    if worker:
        strength, requested_effort = hints
        model = (
            model
            or _TIER_MODELS.get(strength, {}).get(kind)
            or _WORKER_MODELS.get(kind)
        )
        effort = effort or requested_effort or host_pin.worker_effort(model or "")
    return _native_flags(kind, model, effort)


def _native_flags(kind: str, model: str | None, effort: str) -> tuple[str, ...]:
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


def picked_model_args(
    kind: Kind,
    data: JsonObject,
    role: str,
    hints: tuple[str, str],
    *,
    override: bool = False,
) -> tuple[str, ...]:
    """Apply worker defaults to quota picks and keep explicit override fields."""
    raw_model, raw_effort = data.get("model"), data.get("effort")
    model = raw_model if isinstance(raw_model, str) else None
    effort = raw_effort if isinstance(raw_effort, str) else ""
    if override or role in _AGY_DESK_MODELS:
        return model_args_for(kind, model, effort, role=role, hints=hints)
    if kind == "agy":
        return model_args_for(kind, role=role, hints=hints)
    strength, requested_effort = hints
    model = _TIER_MODELS.get(strength, {}).get(kind, model)
    if kind == "grok" and model == DEFAULT_GROK_MODEL:
        model = WORKER_GROK_MODEL
    if requested_effort or host_pin.worker_effort(model or _WORKER_MODELS[kind]):
        effort = requested_effort
    return model_args_for(kind, model, effort, role=role, hints=hints)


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
        by_pane.get(pane_id),
        by_name.get(division_agent),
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
