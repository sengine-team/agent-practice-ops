"""Count parses and incremental line decodes on Agent Ops hot paths."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_ops import config
from agent_ops.dashboard_index import (
    DashboardIndex,
    DecodedLine,
    SourceSpec,
    UsageFact,
    UsageQuery,
)

AS_OF = 1_700_000_000.0
WARM_CONFIG_READS = 20
COLD_EVENT_COUNT = 5


def _fact(index: int) -> UsageFact:
    return UsageFact(
        event_id=f"ev-{index}",
        occurred_at=AS_OF - (100 - index),
        host="codex",
        division="practice",
        repo="agent-practice-ops",
        role="build",
        model="model-a",
        session_id="sess-1",
        input_tokens=1000,
        cached_input_tokens=200,
        output_tokens=100,
        calls=1,
        turns=1,
        context_tokens=1000,
    )


def _measure_config_cache(
    root: Path,
    *,
    force_cache_miss: bool = False,
) -> dict[str, int]:
    cfg_path = root / "config.toml"
    cfg_path.write_text(
        'mode = "observe"\n[desks]\nsleep_after_minutes = 25\n',
        encoding="utf-8",
    )
    config._read_config.cache_clear()
    parses = 0
    real_loads = config.tomllib.loads

    def counting_loads(text: str) -> dict[str, object]:
        nonlocal parses
        parses += 1
        return real_loads(text)

    with patch.object(config.tomllib, "loads", side_effect=counting_loads):
        cold = config.load_config(cfg_path)
        assert cold.default_mode == "observe"
        assert cold.desk_sleep_minutes == 25
        cold_parses = parses
        assert cold_parses > 0, "counter did not observe cold config parse"

        parses = 0
        for _ in range(WARM_CONFIG_READS):
            if force_cache_miss:
                config._read_config.cache_clear()
            warm = config.load_config(cfg_path)
            assert warm == cold
        warm_parses = parses

        parses = 0
        cfg_path.write_text(
            'mode = "enforce"\n[desks]\nsleep_after_minutes = 35\n',
            encoding="utf-8",
        )
        bumped = cfg_path.stat().st_mtime + 2.0
        os.utime(cfg_path, (bumped, bumped))
        reloaded = config.load_config(cfg_path)
        assert reloaded.default_mode == "enforce"
        assert reloaded.desk_sleep_minutes == 35
        invalidated_parses = parses

    config._read_config.cache_clear()
    return {
        "config.cold_parses": cold_parses,
        "config.warm_parses": warm_parses,
        "config.invalidated_parses": invalidated_parses,
    }


def _measure_dashboard_index(
    root: Path,
    *,
    force_replace: bool = False,
) -> dict[str, int]:
    source_path = root / "usage.jsonl"
    database_path = root / "usage.sqlite"
    lines = [
        json.dumps({"idx": idx}).encode("utf-8") + b"\n"
        for idx in range(COLD_EVENT_COUNT)
    ]
    source_path.write_bytes(b"".join(lines))

    decoded = 0

    def decode(
        raw: bytes,
        _source_id: str,
        _line_number: int,
        _prior: str,
    ) -> DecodedLine:
        nonlocal decoded
        decoded += 1
        idx = int(json.loads(raw)["idx"])
        return DecodedLine(facts=(_fact(idx),), state=f"ev-{idx}")

    spec = SourceSpec(source_id="feed", path=source_path, decoder=decode)
    query = UsageQuery(group="role")

    with DashboardIndex(database_path) as index:
        cold_result = index.ingest(spec, observed_at=AS_OF)
        assert cold_result.inserted == COLD_EVENT_COUNT
        assert cold_result.complete
        cold_decoded = decoded
        assert cold_decoded > 0, "counter did not observe cold line decodes"

        decoded = 0
        if force_replace:
            source_path.write_bytes(
                b"".join(
                    json.dumps({"idx": idx, "r": 1}).encode("utf-8") + b"\n"
                    for idx in range(COLD_EVENT_COUNT)
                )
            )
        warm_result = index.ingest(spec, observed_at=AS_OF + 1)
        assert warm_result.complete
        warm_decoded = decoded

        decoded = 0
        with source_path.open("ab") as handle:
            _ = handle.write(
                json.dumps({"idx": COLD_EVENT_COUNT}).encode("utf-8") + b"\n"
            )
        append_result = index.ingest(spec, observed_at=AS_OF + 2)
        assert append_result.inserted == 1
        assert append_result.complete
        append_decoded = decoded

        usage = index.query_usage(query, as_of=AS_OF + 3)
        assert usage.totals.calls == COLD_EVENT_COUNT + 1

    return {
        "index.cold_lines_decoded": cold_decoded,
        "index.warm_lines_decoded": warm_decoded,
        "index.append_lines_decoded": append_decoded,
    }


def measure(
    *,
    force_cache_miss: bool = False,
    force_replace: bool = False,
) -> dict[str, int]:
    with TemporaryDirectory(prefix="ao-perf-") as tmp:
        root = Path(tmp)
        counts: dict[str, int] = {}
        counts.update(_measure_config_cache(root, force_cache_miss=force_cache_miss))
        counts.update(_measure_dashboard_index(root, force_replace=force_replace))
    return counts


if __name__ == "__main__":
    print(json.dumps(measure(), sort_keys=True))
