"""Quiet-result wake filter and the Garden info-only-completion-wake counter."""

from __future__ import annotations

import pytest
from agent_ops.brief_codec import Brief, Severity
from agent_ops.garden_determinism_cmd import is_info_wake
from agent_ops.garden_determinism_parse import TurnActivity, TurnBuilder


def _brief(
    title: str,
    summary: str = "done",
    severity: Severity = "info",
    work: str = "",
    run_id: str = "d-1",
) -> Brief:
    return Brief("b-1", "ap", title, summary, severity, 0.0, run_id=run_id, work=work)


@pytest.mark.parametrize(
    ("brief", "wakes"),
    [
        (_brief("gate: pass all green", "commit: abc"), False),
        (_brief("review done", work="history"), False),
        (_brief("review done", work="action"), True),
        (_brief("review done"), True),
        (_brief("gate: fail tests"), True),
        (_brief("gate: pass", "hold: owner review"), True),
        (_brief("pick one", severity="decision"), True),
        (_brief("stuck", severity="blocker"), True),
        (_brief("note", run_id=""), False),
    ],
)
def test_wakes_desk_skips_only_quiet_results(brief: Brief, wakes: bool) -> None:
    assert brief.wakes_desk is wakes


def _wake(prompt: str, truncated: bool = False) -> bool:
    turn = TurnActivity(prompt, ("Bash",), ("agent-ops brief list",), None, truncated)
    return is_info_wake(turn, False, {"readonly"})


def test_counts_only_when_every_listed_notice_is_quiet() -> None:
    quiet = (
        "2 unread inbox notice(s) for `ap` "
        "(h-1: brief b-1 [info] d-1: gate: pass x; h-2: dispatch d-2 outcome=merged)"
    )
    mixed = (
        "2 unread inbox notice(s) for `ap` "
        "(h-1: brief b-1 [info] d-1: gate: pass x; h-2: Please rebase the plan)"
    )
    more = "11 unread inbox notice(s) for `ap` (h-1: brief b-1 [info] d-1: ok; +1 more)"
    assert _wake(quiet)
    assert not _wake(mixed)
    assert not _wake(more)


def test_truncated_prompt_list_is_unknown() -> None:
    prompt = "1 unread inbox notice(s) for `ap` (h-1: brief b-1 [info] d-1: gate: pass)"
    assert _wake(prompt)
    assert not _wake(prompt, truncated=True)


def test_turn_builder_marks_clipped_prompts() -> None:
    builder = TurnBuilder()
    builder.start_turn("x" * 401)
    builder.add_tool("Bash", ("ls",))
    builder.start_turn("short")
    builder.add_tool("Bash", ("ls",))
    turns = builder.build().turns
    assert [t.prompt_truncated for t in turns] == [True, False]
