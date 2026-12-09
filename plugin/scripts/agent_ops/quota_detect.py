"""Engine detection and model/effort CLI flag helpers for ``quota_select``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

Kind = Literal["claude", "codex", "grok", "agy"]
KINDS: tuple[Kind, ...] = ("claude", "codex", "grok", "agy")
OVERSEE_AGY_MODEL = "gemini-4-hydrogen-high"
DIVISION_AGY_MODEL = "gemini-4-hydrogen-medium"
WORKER_AGY_MODEL = "gemini-4-neon-high"
DEFAULT_CODEX_MODEL = "gpt-6.2-sol"
DEFAULT_CODEX_EFFORT = "medium"
_AGY_ROLE_MODELS = {"oversee": OVERSEE_AGY_MODEL, "route": DIVISION_AGY_MODEL}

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
    for kind in KINDS:
        if raw == kind:
            return kind
    return None


def default_model_args(kind: str, role: str = "build") -> tuple[str, ...]:
    """Return role-appropriate default model flags within ``kind``."""
    if kind == "codex":
        return (
            "-m",
            DEFAULT_CODEX_MODEL,
            "-c",
            f"model_reasoning_effort={DEFAULT_CODEX_EFFORT}",
        )
    if kind == "agy":
        return ("--model", _AGY_ROLE_MODELS.get(role, WORKER_AGY_MODEL))
    return ()


def model_args_for(
    kind: str, model: str = "", effort: str = "", *, role: str = "build"
) -> tuple[str, ...]:
    """Build native model and effort CLI flags for ``kind``."""
    if kind == "codex":
        return (
            "-m",
            model or DEFAULT_CODEX_MODEL,
            "-c",
            f"model_reasoning_effort={effort or DEFAULT_CODEX_EFFORT}",
        )
    args = ["--model", model] if model else list(default_model_args(kind, role))
    if effort:
        args.extend(["--effort", effort])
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
