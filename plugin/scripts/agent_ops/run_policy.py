"""Run policy parsed from a plan's ``## Run policy`` section."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.tiers import Mode, parse_irreversibility

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_YES = frozenset({"yes", "true"})
_NO = frozenset({"no", "false"})
_DISABLED = frozenset({"", "-", "none", "off", "disabled"})
_CODE = re.compile(r"`([^`]+)`")
_THRASH = ("thrash_sessions", "thrash_repeats", "thrash_sessions_denied")
_KEYS = frozenset(
    {
        "allow_proposed_up_to_rev",
        "allow_proposed_research",
        "max_workers",
        "max_t3_consults",
        "backlog_paths",
        "backlog_cmd",
        "hard_stops",
    }
) | frozenset(_THRASH)


@dataclass(frozen=True)
class RunPolicy:
    """Delegated authority bounds for a run (``None`` disables Proposed builds)."""

    allow_proposed_up_to_rev: int | None = None
    allow_proposed_research: bool = True
    max_workers: int | None = None
    max_t3_consults: int | None = None
    backlog_paths: tuple[str, ...] = ()
    backlog_cmd: tuple[str, ...] = ()
    hard_stops: tuple[str, ...] = ()
    thrash: tuple[int, int, int] = (12, 5, 3)


def _bad(problem: str) -> ValueError:
    return ValueError(f"The plan's ## Run policy section: {problem}")


def _parse_bool(key: str, raw: str) -> bool:
    low = raw.strip().lower()
    if low in _YES | _NO:
        return low in _YES
    raise _bad(f"{key} must be yes/true or no/false, not {raw!r}")


def _parse_pos_int(key: str, raw: str) -> int | None:
    low = raw.strip().lower()
    if low in _DISABLED:
        return None
    if low.isdigit() and int(low) >= 1:
        return int(low)
    raise _bad(f"{key} must be a positive integer or none, not {raw!r}")


def _thrash(source: Mapping[str, object]) -> tuple[int, int, int]:
    found = [str(source.get(k, RunPolicy.thrash[i])) for i, k in enumerate(_THRASH)]
    if not all(v.strip().isdigit() for v in found):
        raise _bad(f"{', '.join(_THRASH)} must be non-negative integers, not {found}")
    sessions, repeats, denied = (int(v) for v in found)
    return sessions, repeats, denied


def _parse_rev_ceiling(raw: str) -> int | None:
    if raw.strip().lower() in _DISABLED:
        return None
    try:
        return parse_irreversibility(raw)
    except ValueError as exc:
        raise _bad(f"allow_proposed_up_to_rev: {exc}") from exc


def _parse_csv(raw: str) -> tuple[str, ...]:
    if raw.strip().lower() in _DISABLED:
        return ()
    return tuple(p.strip().strip("`") for p in raw.split(",") if p.strip())


def _parse_cmd(raw: str) -> tuple[str, ...]:
    text = raw.strip()
    if text.lower() in _DISABLED:
        return ()
    match = _CODE.fullmatch(text)
    if match is None:
        raise _bad("backlog_cmd must be one command in backticks or none")
    parts = shlex.split(match.group(1))
    if not parts:
        raise _bad("backlog_cmd is empty")
    return tuple(parts)


def parse_run_policy(lines: Sequence[str]) -> RunPolicy | None:
    """Parse ``## Run policy`` lines; None when no keys are declared."""
    pairs: dict[str, str] = {}
    for line in lines:
        text = line.strip().removeprefix("- ").removeprefix("* ").strip()
        if ":" not in text:
            continue
        key_raw, value = text.split(":", 1)
        key = key_raw.strip().strip("`*").lower().replace("-", "_").replace(" ", "_")
        if key not in _KEYS:
            raise _bad(f"unknown key {key_raw.strip()!r}")
        pairs[key] = value.strip()
    if not pairs:
        return None
    return RunPolicy(
        allow_proposed_up_to_rev=_parse_rev_ceiling(
            pairs.get("allow_proposed_up_to_rev", "none")
        ),
        allow_proposed_research=_parse_bool(
            "allow_proposed_research", pairs.get("allow_proposed_research", "yes")
        ),
        max_workers=_parse_pos_int("max_workers", pairs.get("max_workers", "none")),
        max_t3_consults=_parse_pos_int(
            "max_t3_consults", pairs.get("max_t3_consults", "none")
        ),
        backlog_paths=_parse_csv(pairs.get("backlog_paths", "")),
        backlog_cmd=_parse_cmd(pairs.get("backlog_cmd", "")),
        hard_stops=_parse_csv(pairs.get("hard_stops", "")),
        thrash=_thrash(pairs),
    )


def to_dict(policy: RunPolicy) -> JsonObject:
    """Serialize RunPolicy to a JSON-compatible object."""
    return JsonObject(
        {
            "allow_proposed_up_to_rev": policy.allow_proposed_up_to_rev,
            "allow_proposed_research": policy.allow_proposed_research,
            "max_workers": policy.max_workers,
            "max_t3_consults": policy.max_t3_consults,
            "backlog_paths": list(policy.backlog_paths),
            "backlog_cmd": list(policy.backlog_cmd),
            "hard_stops": list(policy.hard_stops),
            **dict(zip(_THRASH, policy.thrash, strict=True)),
        }
    )


def _opt_int(raw: JsonObject, key: str) -> int | None:
    val = raw.get(key)
    if val is None:
        return None
    if not isinstance(val, bool) and isinstance(val, int) and val >= 1:
        return val
    raise ValueError(key)


def _str_tuple(raw: JsonObject, key: str) -> tuple[str, ...]:
    val = raw.get(key, [])
    if is_list(val) and all(isinstance(item, str) for item in val):
        return tuple(item for item in val if isinstance(item, str))
    raise ValueError(key)


def from_dict(raw: object) -> RunPolicy:
    """Deserialize RunPolicy from a JSON object or raise ValueError."""
    if not isinstance(raw, JsonObject):
        raise ValueError("run_policy")
    rev_raw = raw.get("allow_proposed_up_to_rev")
    research = raw.get("allow_proposed_research", True)
    if not isinstance(research, bool):
        raise ValueError("allow_proposed_research")
    return RunPolicy(
        allow_proposed_up_to_rev=None
        if rev_raw is None
        else parse_irreversibility(rev_raw),
        allow_proposed_research=research,
        max_workers=_opt_int(raw, "max_workers"),
        max_t3_consults=_opt_int(raw, "max_t3_consults"),
        backlog_paths=_str_tuple(raw, "backlog_paths"),
        backlog_cmd=_str_tuple(raw, "backlog_cmd"),
        hard_stops=_str_tuple(raw, "hard_stops"),
        thrash=_thrash(raw),
    )


def can_auto_approve_addition(
    policy: RunPolicy | None, added_irreversibility: int, added_mode: Mode
) -> bool:
    """Whether Run policy authorizes auto-approving one newly added unit."""
    if policy is None:
        return False
    if added_mode == "research":
        return policy.allow_proposed_research
    ceiling = policy.allow_proposed_up_to_rev
    return ceiling is not None and added_irreversibility <= ceiling
