"""CLI and TOML updater for ``agent-ops desks pin``."""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops.host_pin import KINDS, config_file, desk_pin_allowed, pin_summary

if TYPE_CHECKING:
    import argparse

_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*=")


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def register_pin(actions: _SubParsers) -> None:
    """Register the ``pin`` subcommand on ``agent-ops desks``."""
    pin = actions.add_parser("pin", help="inspect, set or clear desk/chat host pins")
    _ = pin.add_argument("--kind", choices=KINDS, default="")
    _ = pin.add_argument("--model", default="", help="native model ID")
    _ = pin.add_argument("--scope", choices=("desks", "chat", "all"), default="all")
    _ = pin.add_argument("--show", action="store_true", help="show effective pins")
    _ = pin.add_argument("--clear", action="store_true", help="clear configured pin")


def _append_section(text: str, section: str, updates: dict[str, str | None]) -> str:
    added = [f'{k} = "{v}"\n' for k, v in updates.items() if v is not None]
    if not added:
        return text
    sep = "\n" if text and not text.endswith("\n") else ""
    gap = "\n" if text else ""
    return f"{text}{sep}{gap}[{section}]\n{''.join(added)}"


def _rewrite_body(
    lines: list[str], updates: dict[str, str | None]
) -> tuple[list[str], set[str]]:
    body: list[str] = []
    seen: set[str] = set()
    for ln in lines:
        match = _KEY_RE.match(ln.lstrip())
        key = match.group(1) if match else ""
        if key not in updates:
            body.append(ln)
            continue
        seen.add(key)
        if (val := updates[key]) is not None:
            body.append(f'{key} = "{val}"\n')
    return body, seen


def patch_section(text: str, section: str, updates: dict[str, str | None]) -> str:
    """Update or remove keys in ``[section]`` while preserving other TOML content."""
    lines = text.splitlines(keepends=True)
    header = f"[{section}]"
    start = next(
        (i for i, ln in enumerate(lines) if ln.split("#", 1)[0].strip() == header), -1
    )
    if start < 0:
        return _append_section(text, section, updates)
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")),
        len(lines),
    )
    body, seen = _rewrite_body(lines[start + 1 : end], updates)
    extra = [
        f'{k} = "{v}"\n' for k, v in updates.items() if k not in seen and v is not None
    ]
    return "".join([*lines[: start + 1], *extra, *body, *lines[end:]])


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _ = handle.write(text)
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _pin_updates(kind: str, model: str, clear: bool) -> dict[str, str | None]:
    if clear:
        return {"kind": None, "model": None}
    updates: dict[str, str | None] = {}
    if kind:
        updates["kind"] = kind
    if model:
        updates["model"] = model
    elif kind:
        updates["model"] = None
    return updates


def is_read_only(args: argparse.Namespace) -> bool:
    """Return True when ``desks pin`` only inspects effective pins."""
    if bool(getattr(args, "show", False)):
        return True
    return not (
        getattr(args, "kind", "")
        or getattr(args, "model", "")
        or getattr(args, "clear", False)
    )


def cmd_pin(args: argparse.Namespace) -> int:
    """Run ``agent-ops desks pin`` to inspect, set, or clear desk/chat pins."""
    scope = str(getattr(args, "scope", "all") or "all")
    sections = ("desks", "chat") if scope == "all" else (scope,)
    cfg = config_file()
    if not is_read_only(args):
        text = cfg.read_text(encoding="utf-8") if cfg.is_file() else ""
        updates = _pin_updates(
            str(getattr(args, "kind", "") or "").strip(),
            str(getattr(args, "model", "") or "").strip(),
            bool(getattr(args, "clear", False)),
        )
        if "desks" in sections and not desk_pin_allowed(
            updates.get("kind"), updates.get("model")
        ):
            print("The standing desk pool excludes Grok.", file=sys.stderr)
            return 1
        for sec in sections:
            text = patch_section(text, sec, updates)
        _write_atomic(cfg, text)
    for sec in sections:
        print(pin_summary(sec, cfg))
    return 0
