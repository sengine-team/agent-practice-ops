"""Read local, versioned prices for dashboard estimates."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops.dashboard_index_types import ModelRate, RateBook

if TYPE_CHECKING:
    from pathlib import Path


class _Object(dict[str, object]):
    """A JSON object decoded with string keys."""


def _price(value: object) -> int:
    if type(value) is int and value >= 0:
        return value
    raise ValueError("Dashboard rates must be nonnegative integer USD micros")


def load_rates(path: Path | None) -> RateBook:
    """Read local USD micros per million tokens for each priced model."""
    if path is None:
        return RateBook()
    document: object = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=_Object
    )
    match document:
        case {"version": str(version), "models": _Object() as models} if version:
            rates: dict[str, ModelRate] = {}
            for model, raw in models.items():
                if not isinstance(raw, _Object):
                    raise ValueError("Invalid dashboard model rate")
                rates[model] = ModelRate(
                    input_usd_micros_per_million=_price(
                        raw.get("input_usd_micros_per_million")
                    ),
                    output_usd_micros_per_million=_price(
                        raw.get("output_usd_micros_per_million")
                    ),
                    cached_input_usd_micros_per_million=_price(
                        raw.get("cached_input_usd_micros_per_million", 0)
                    ),
                )
            return RateBook(version=version, rates=rates)
        case _:
            raise ValueError("Dashboard rates require a version and a models object")
