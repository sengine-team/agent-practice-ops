"""Recognize only complete startup screens and preserve trust vetoes."""

from agent_ops import startup_prompts as screens


def test_trust_dialogs_and_vetoes() -> None:
    grok = "Do you trust the contents of this directory?\nYes, proceed y\nNo, quit n"
    assert screens.trust_keys(grok, "grok") == ("y", "enter")
    assert screens.trust_keys(grok + "\nNew input", "grok") == ()
    assert screens.trust_keys(grok, "unknown") == ()
    assert screens.trust_keys("Quick safety check", "claude") == ()
    assert screens.trust_keys(
        "Quick safety check\n> No, exit\nYes, proceed", "claude"
    ) == ("down", "enter")
    codex = "Do you trust the contents of this directory?\nYes, continue"
    assert screens.trust_keys(codex, "codex") == ("enter",)
    assert not screens.trust_keys(codex + "\nHooks need review", "codex")
    assert not screens.trust_keys("Trust this folder? [y/n]\nPrivacy notice", "agy")
    assert screens.hook_dialog("Hooks need\nreview")
    assert screens.hook_dialog("Usage limit reached", pinned=True)
    assert not screens.hook_dialog("Usage limit reached")


def test_agy_command_deny_rule_is_not_unsafe_marker() -> None:
    echoed = 'agy --settings {"permissions":{"deny":["command(git tag --delete)"]}}'
    assert not screens.has_unsafe_marker(echoed.lower())
    assert screens.is_folder_trust_prompt(f"{echoed}\nTrust this folder? [y/n]", "agy")
    assert screens.is_agy_ready_or_banner(f"{echoed}\nAntigravity CLI", "agy")
    assert screens.has_unsafe_marker(f"{echoed}\nConfirm delete?".lower())
    assert not screens.is_agy_ready_or_banner(
        f"{echoed}\nAntigravity CLI\nConfirm delete?", "agy"
    )
