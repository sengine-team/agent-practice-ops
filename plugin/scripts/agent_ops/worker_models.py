"""Select Codex worker models and translate native host model flags."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import divisions

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


CODEX_MODELS_ENV = "AGENT_OPS_CODEX_MODELS"
DEFAULT_CODEX_MODELS = "gpt-6.2-astra,gpt-6.1-sol"


def _next_codex_model(environ: Mapping[str, str]) -> str | None:
    configured = environ.get(CODEX_MODELS_ENV, DEFAULT_CODEX_MODELS)
    models = tuple(
        dict.fromkeys(
            model for item in configured.split(",") if (model := item.strip())
        )
    )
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
    flags = ("-m", "--model") if kind in ("codex", "grok") else ("--model",)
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


def launch_args(
    kind: str,
    extra: tuple[str, ...],
    model: str | None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Apply the requested model or rotate through the configured Codex worker models."""
    if model is None and kind != "codex":
        return extra
    _, remaining = _extract_model(kind, extra)
    selected = model
    if kind == "codex" and selected is None:
        selected = _next_codex_model(os.environ if environ is None else environ)
    flag = "-m" if kind == "codex" else "--model"
    return (*remaining, flag, selected) if selected else remaining
