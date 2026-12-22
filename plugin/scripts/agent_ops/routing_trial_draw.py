"""Routing trial draw."""

from __future__ import annotations

import hashlib
import random

from agent_ops.jsontypes import JsonObject, is_list

_ARMS = {
    "plan-builder": (
        "ordinary/economy",
        "ordinary/strong",
        "detailed/economy",
        "detailed/strong",
    ),
    "refinement": ("refine/economy", "immediate/strong"),
    "check": ("usual", "extra"),
    "builder": ("reference", "grok-4.7"),
}

_MATRIX = (
    ("refine", "refine", "terra", "luna", "luna"),
    ("refine", "refine", "sol", "terra", "haiku"),
    ("refine", "refine", "sonnet", "terra", "helium"),
    ("neon", "neon", "opus", "sol", "terra"),
    ("astra/fable", "astra/fable", "astra/fable", "neon", "sol"),
)


def text(row: JsonObject, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {key}")
    return value


def _levels(raw: object) -> list[int]:
    if not is_list(raw) or not raw:
        raise ValueError("Need intake scores")
    levels: list[int] = []
    for item in raw:
        if type(item) is not int or not 0 <= item <= 4:
            raise ValueError("Invalid score")
        levels.append(item)
    return levels


def _available(choices: object, arms: tuple[str, ...]) -> bool:
    return isinstance(choices, JsonObject) and all(
        isinstance(choices.get(a), str)
        and str(choices[a]).strip()
        and not any(old in str(choices[a]).lower() for old in ("carbon", "hydrogen"))
        for a in ("control", *arms)
    )


def draw(row: JsonObject, seed: bytes) -> JsonObject:
    arms = _ARMS[text(row, "comparison")]
    feature = text(row, "feature")
    c, d = max(_levels(row.get("complexity"))), min(_levels(row.get("determinism")))
    choices = row.get("choices")
    eligible = _available(choices, arms)
    if len(seed) < 16:
        raise ValueError("Need a private seed of at least 16 bytes")
    slot = random.Random(seed + b"\0" + feature.encode()).randrange(100)
    arm = (
        "outside"
        if slot < 90
        else "control"
        if slot < 92
        else arms[(slot - 92) * len(arms) // 8]
    )
    if (
        not eligible
        or row.get("independent_low_risk") is not True
        or not row.get("evidence")
    ):
        arm = "excluded"
    return JsonObject(
        arm=arm,
        slot=slot if arm != "excluded" else None,
        assigned=choices.get(arm)
        if isinstance(choices, JsonObject) and arm not in ("excluded", "outside")
        else None,
        reason=(
            "unavailable route"
            if not eligible
            else "missing evidence or ineligible feature"
        )
        if arm == "excluded"
        else None,
        complexity=c,
        determinism=d,
        recommendation=_MATRIX[c][d] if arm != "excluded" else "abstain",
        generator="python-random-v2/nul-utf8",
        seed_digest=hashlib.sha256(seed).hexdigest(),
        percent={"outside": 90, "control": 2, **dict.fromkeys(arms, 8 // len(arms))},
    )
