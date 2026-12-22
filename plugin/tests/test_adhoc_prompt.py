"""Summaries of the approval prompts a blocked agent pane shows."""

from __future__ import annotations

import pytest
from agent_ops import garden_escalate
from agent_ops.adhoc_prompt import approval_prompt_detail

_CODEX = """
  Would you like to run the following command?

  $ agent-ops brief list

\u203a 1. Yes, proceed (y)
  2. No, and tell Codex what to do differently (esc)
"""

_CLAUDE = """
╭──────────────────────────────╮
│ Bash command                 │
│                              │
│   agent-ops brief list       │
│   List open briefs           │
│                              │
│ Do you want to proceed?      │
│ \u276f 1. Yes                     │
│   2. No                      │
╰──────────────────────────────╯
"""


def _detail(pane: str) -> str:
    lines = [line.strip() for line in pane.splitlines() if line.strip()]
    return approval_prompt_detail(lines, str.upper)


@pytest.mark.parametrize(
    ("pane", "want"),
    [
        (_CODEX, "approval prompt: AGENT-OPS BRIEF LIST"),
        (_CLAUDE, "approval prompt: AGENT-OPS BRIEF LIST"),
        ("working...\nwaiting for input\n", "last line: WAITING FOR INPUT"),
        ("Allow command?\n", "approval prompt"),
        ("", ""),
    ],
)
def test_approval_prompt_detail_redacts_what_it_names(pane: str, want: str) -> None:
    assert _detail(pane) == want


def test_a_changing_last_line_keeps_one_escalation_key() -> None:
    for moment, clock in ((1.0, "0:01"), (7201.0, "0:02")):
        line = f"herdr: blocked agent w (p1) \u2014 last line: waiting {clock}"
        [entry] = garden_escalate.escalate("agent-practice", [line], now=moment)

    assert (entry.passes, entry.text.endswith("0:02")) == (2, True)
