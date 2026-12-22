from __future__ import annotations

import pytest
from agent_ops.herdr_quota_text import shows_agy_quota_modal

MENU = """⚠ You've reached your Google AI Ultra quota limit.
────────────────────────────────────────────────────────────
>
────────────────────────────────────────────────────────────
Antigravity CLI  quota limit reached
Quota limit reached  (Google AI Ultra)

> Add AI credits
  Purchase top-up credits in your browser
  Switch model
  Continue with another available model (/model)
  Not now
  Wait until quota resets tomorrow at 9:54 AM

Keyboard: ↑/↓ Navigate  enter Select  esc Close

                                               auto · Gemini Neon · low
"""


def test_active_menu_matches_with_purchase_row_selected() -> None:
    assert shows_agy_quota_modal(MENU)
    assert shows_agy_quota_modal(MENU.replace("Antigravity CLI ", "ANTIGRAVITY   cli"))


@pytest.mark.parametrize(
    "screen",
    [
        f"{MENU}\n──────────\n> \n",
        MENU.replace("Keyboard:", "Notes:"),
        MENU.replace("enter Select  esc Close", "esc Close"),
        MENU.replace("Antigravity CLI  quota limit reached", "quota limit reached"),
        "",
    ],
    ids=["later-composer", "quoted-help", "missing-select", "other-title", "empty"],
)
def test_inactive_or_partial_menu_does_not_match(screen: str) -> None:
    assert not shows_agy_quota_modal(screen)
