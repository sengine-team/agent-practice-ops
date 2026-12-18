"""Select Codex worker models and translate native host model flags."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from agent_ops import divisions

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


CODEX_MODELS_ENV = "AGENT_OPS_CODEX_MODELS"
DEFAULT_CODEX_MODELS = "gpt-6.2-sol"
_CODEX_MODEL_FLAG = "-m"
_LONG_MODEL_FLAG = "--model"
_MODEL_FLAGS = {
    "codex": (_CODEX_MODEL_FLAG, _LONG_MODEL_FLAG),
    "grok": (_CODEX_MODEL_FLAG, _LONG_MODEL_FLAG),
}


class WorkerPolicyError(ValueError):
    """A temporary worker policy cannot authorize a launch."""


def codex_workers_only() -> bool:
    """Read the worker cutoff and check quota before allowing a pinned launch."""
    if not worker_codex_pin_active():
        return False
    _check_codex_worker_quota()
    return True


def codex_pin_applies(kind: str | None) -> bool:
    return kind in (None, "", "codex") and codex_workers_only()


def worker_codex_pin_active() -> bool:
    """Return whether the temporary Codex worker pin is still active."""
    source = divisions.state_path() / "worker-codex-until"
    try:
        until = datetime.fromisoformat(source.read_text(encoding="utf-8").strip())
        if until.utcoffset() is None:
            raise ValueError("expected a timestamp with a time zone")
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        raise WorkerPolicyError(
            f"Cannot read worker Codex cutoff {source}: {exc}"
        ) from exc
    return datetime.now(UTC) < until


def explicit_kind_override_note(kind: str | None) -> str:
    """Describe an explicit host choice that supersedes the temporary worker pin."""
    if not kind or kind == "codex":
        return ""
    try:
        active = worker_codex_pin_active()
    except WorkerPolicyError:
        return f"Using explicit --kind {kind} despite an unreadable worker-codex-until pin."
    if active:
        return f"Explicit --kind {kind} overrides the temporary worker-codex-until pin."
    return ""


def _check_codex_worker_quota() -> None:
    try:
        status = subprocess.run(
            ["agent-quota", "default", "--json", "--no-refresh"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        data: object = json.loads(status.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise WorkerPolicyError(f"Cannot check Codex worker quota: {exc}") from exc
    scores = (
        cast("dict[object, object]", data).get("scores")
        if isinstance(data, dict)
        else None
    )
    left = _codex_quota_remaining(scores)
    if not isinstance(left, (int, float)) or isinstance(left, bool):
        raise WorkerPolicyError("Codex worker held because quota is unavailable")
    if left <= 0:
        raise WorkerPolicyError("Codex worker held because its quota is exhausted")


def _codex_quota_remaining(scores: object) -> object:
    if not isinstance(scores, list):
        return None
    for entry in cast("list[object]", scores):
        if isinstance(entry, dict):
            score = cast("dict[object, object]", entry)
            if score.get("agent") == "codex":
                return score.get("left_pct")
    return None


def _next_codex_model(environ: Mapping[str, str]) -> str | None:
    configured = environ.get(CODEX_MODELS_ENV, DEFAULT_CODEX_MODELS)
    trimmed = map(str.strip, configured.split(","))
    models = tuple(dict.fromkeys(filter(bool, trimmed)))
    if len(models) < 2:
        return next(iter(models), None)
    cursor = divisions.state_path() / "codex-worker-model-index"
    with divisions.file_lock(cursor):
        previous = cursor.read_text(encoding="utf-8").strip() if cursor.exists() else ""
        index = (int(previous) if previous.isdecimal() else 0) % len(models)
        divisions.atomic_write(cursor, str((index + 1) % len(models)))
    return models[index]


def _extract_model(
    kind: str, args: Sequence[str]
) -> tuple[str | None, tuple[str, ...]]:
    flags = _MODEL_FLAGS.get(kind, (_LONG_MODEL_FLAG,))
    model: str | None = None
    remaining: list[str] = []
    values = iter(args)
    for arg in values:
        flag, sep, value = arg.partition("=")
        if flag in flags:
            model = (value if sep else next(values, "")) or None
        else:
            remaining.append(arg)
    return model, tuple(remaining)


def cli_model(kind: str, args: Sequence[str]) -> str | None:
    """Read the model requested by the native launch flags, if set."""
    return _extract_model(kind, args)[0]


def _replace_codex_effort(args: tuple[str, ...], effort: str) -> tuple[str, ...]:
    if not effort:
        return args
    return tuple(
        f"model_reasoning_effort={effort}"
        if arg.startswith("model_reasoning_effort=")
        else arg
        for arg in args
    )


def launch_args(
    kind: str,
    extra: tuple[str, ...],
    model: str | None,
    environ: Mapping[str, str] | None = None,
    *,
    default_effort: Callable[[str], str] | None = None,
) -> tuple[str, ...]:
    """Apply the requested model or rotate through the configured Codex worker models."""
    if model is None and kind != "codex":
        return extra
    current, remaining = _extract_model(kind, extra)
    if model is None:
        env = os.environ if environ is None else environ
        model = None if CODEX_MODELS_ENV in env else current
        model = model or _next_codex_model(env)
        if model and default_effort:
            remaining = _replace_codex_effort(remaining, default_effort(model))
    flag = _CODEX_MODEL_FLAG if kind == "codex" else _LONG_MODEL_FLAG
    return (*remaining, flag, model) if model else remaining


def codex_config_args(
    kind: str, args: tuple[str, ...], config: Sequence[str]
) -> tuple[str, ...]:
    """Append each ``KEY=VALUE`` as a per-launch Codex ``-c`` override.

    The override applies to this launch only; ~/.codex/config.toml is never written.
    """
    if not config:
        return args
    if kind != "codex":
        raise ValueError(f"--codex-config applies only to codex workers, not {kind}")
    for item in config:
        key, sep, _ = item.partition("=")
        if not sep or not key.strip() or key != key.strip():
            raise ValueError(f"--codex-config expects KEY=VALUE, got {item!r}")
    return (*args, *(arg for item in config for arg in ("-c", item)))
