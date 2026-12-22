"""Retrying a run command should not duplicate its transition event."""

import json

from agent_ops import cli_runs, paths
from agent_ops.declare import parse_short
from agent_ops.runs import create_run


def test_repeated_end_logs_one_transition() -> None:
    run = parse_short("8h fix the cache", 1_800_000_000.0)
    create_run(run)
    assert cli_runs.end(run.id) == 0
    assert cli_runs.end(run.id) == 0
    events = [json.loads(line) for line in paths.events_file().read_text().splitlines()]
    assert [row["run"] for row in events if row["kind"] == "end"] == [run.id]
