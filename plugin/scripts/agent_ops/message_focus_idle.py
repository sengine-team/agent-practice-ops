"""Track focused-pane idle stability for inbox pointer delivery.

It checks optional Herdr input
timestamps when present and otherwise tracks how long a focused pane has kept
an unchanged empty composer across delivery ticks.
"""

from __future__ import annotations

import math
import os
import re
import time
from hashlib import sha256
from typing import TYPE_CHECKING

from agent_ops.message_screen import draft_in_composer

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.message_screen import Output

FOCUSED_IDLE_SECONDS = 60.0
_INPUT_TIME_KEYS = (
    ("last_input_unix_ms", 1000.0),
    ("last_input_unix", 1.0),
    ("last_input_at", 1.0),
)


def agent_text(agent: Mapping[str, object], key: str) -> str:
    value = agent.get(key)
    return value.strip() if isinstance(value, str) else ""


def _finite_number(raw: object) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        num = float(raw)
        return num if math.isfinite(num) else None
    return None


def _herdr_input_idle(agent: Mapping[str, object], now: float) -> float | None:
    for key, scale in _INPUT_TIME_KEYS:
        stamp = _finite_number(agent.get(key))
        if stamp is not None and stamp > 0:
            return max(0.0, now - stamp / scale)
    idle_s = _finite_number(agent.get("input_idle_seconds"))
    return idle_s if idle_s is not None and idle_s >= 0 else None


def _focus_signature(agent: Mapping[str, object], status: str, screen: str) -> str:
    parts = (
        agent_text(agent, "pane_id"),
        agent_text(agent, "terminal_id"),
        status,
        str(agent.get("state_change_seq", "")),
        str(agent.get("completion_seq", "")),
        str(agent.get("revision", "")),
        screen,
    )
    return sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _focus_since(path: Path, signature: str) -> float | None:
    try:
        ts_text, saved = path.read_text(encoding="utf-8").splitlines()
        since = float(ts_text)
    except (OSError, ValueError):
        return None
    return since if saved == signature and math.isfinite(since) else None


def _write_focus(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    _ = tmp.write_text(payload, encoding="utf-8")
    _ = tmp.replace(path)


def _focus_stable(path: Path, signature: str, now: float) -> bool:
    since = _focus_since(path, signature)
    if since is None or since > now:
        _write_focus(path, f"{now}\n{signature}\n")
        return False
    if now - since < FOCUSED_IDLE_SECONDS:
        return False
    path.unlink(missing_ok=True)
    return True


def clear_focus(focus_state: Path | None) -> None:
    """Remove any saved focused-idle stability timestamp."""
    if focus_state is not None:
        focus_state.unlink(missing_ok=True)


def ready_focus_state(mark: Path, *, ready: bool) -> Path | None:
    """Return the focus-idle state path when ready, else clear it and return None."""
    state = mark.with_suffix(".focus-idle")
    if ready:
        return state
    state.unlink(missing_ok=True)
    return None


def unreadable_hold(name: str, *, focused: bool) -> str:
    """Return the hold message when a pane's visible composer cannot be read."""
    if focused:
        return f"{name} is focused; held until the composer is idle"
    return f"{name} composer could not be read; held until it is empty"


def focus_gate(
    name: str,
    agent: Mapping[str, object],
    screen: str,
    focus_state: Path | None,
    now: float | None = None,
) -> str:
    """Clear focus state when unfocused, or require >= 60s idle when focused."""
    if agent.get("focused") is not True:
        clear_focus(focus_state)
        return ""
    if focus_state is None:
        return f"{name} is focused; held until the composer is idle"
    moment = time.time() if now is None else now
    idle_s = _herdr_input_idle(agent, moment)
    if idle_s is not None:
        focus_state.unlink(missing_ok=True)
        ready = idle_s >= FOCUSED_IDLE_SECONDS
    else:
        status = agent_text(agent, "agent_status").lower() or "unknown"
        ready = _focus_stable(
            focus_state, _focus_signature(agent, status, screen), moment
        )
    return "" if ready else f"{name} is focused; held until the composer is idle"


_RATING_SURVEY = re.compile(
    r"How is Claude doing this session\?.*?1: Bad\s+2: Fine\s+3: Good\s+0: Dismiss",
    re.DOTALL,
)


def survey_hold(name: str, screen: str, *, draft: bool) -> str:
    """Hold for Claude's session-rating survey first, then for a draft."""
    if _RATING_SURVEY.search(screen):
        return f"{name} has the session-rating prompt open; held until it closes"
    return (
        f"{name} has a draft in the composer; held until it is empty" if draft else ""
    )


def urgent_hold(
    target: str,
    agent: Mapping[str, object],
    herdr: Callable[[list[str]], Output],
    *,
    focus_state: Path | None = None,
) -> str:
    """Bypass working/focus holds for --urgent delivery while keeping draft/survey safety."""
    name = agent_text(agent, "name") or target
    clear_focus(focus_state)
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0:
        return unreadable_hold(name, focused=False)
    return survey_hold(name, screen.stdout, draft=draft_in_composer(screen.stdout))


def idle_hold(
    target: str,
    agent: Mapping[str, object],
    herdr: Callable[[list[str]], Output],
    *,
    focus_state: Path | None = None,
    now: float | None = None,
) -> str:
    """Return why ``agent`` must not be typed into now, or "" when it is safe."""
    status = agent_text(agent, "agent_status").lower() or "unknown"
    name = agent_text(agent, "name") or target
    effective = (
        "idle"
        if (
            status,
            agent.get("background_working"),
            agent.get("interactive_ready"),
        )
        == ("working", True, True)
        else status
    )
    if effective not in {"idle", "done"}:
        clear_focus(focus_state)
        return f"{name} is {status}; held until the pane is idle"
    focused = agent.get("focused") is True
    if focused and focus_state is None:
        return f"{name} is focused; held until the composer is idle"
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0:
        clear_focus(focus_state)
        return unreadable_hold(name, focused=focused)
    draft = draft_in_composer(screen.stdout)
    if hold := survey_hold(name, screen.stdout, draft=draft):
        clear_focus(focus_state)
        return hold
    return focus_gate(name, agent, screen.stdout, focus_state, now)
