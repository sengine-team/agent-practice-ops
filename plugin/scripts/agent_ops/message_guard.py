from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import message_shell

if TYPE_CHECKING:
    from collections.abc import Sequence

HERDR_PROMPT_REASON = "Use agent-ops message instead of raw herdr agent prompt."
OVERSEE_WALKY_REASON = (
    "Do not WalkyTalky oversee. "
    "Use agent-ops brief add or agent-ops message oversee --kind wake."
)
_HERDR_VALUE = frozenset({"--machine", "--remote", "--remote-keybindings", "--session"})
_SHELLS = frozenset({"ash", "bash", "dash", "ksh", "mksh", "sh", "zsh"})
_SHELL_VALUE = frozenset({"-O", "+O", "-o", "+o", "--rcfile", "--init-file"})


def deny_reason(command: str) -> str:
    for tokens in message_shell.command_groups(command):
        reason = _deny(tokens)
        if reason:
            return reason
    return ""


def _deny(tokens: Sequence[str]) -> str:
    words = message_shell.ready_command(tokens)
    if not words:
        return ""
    if " " in words[0]:
        return _deny([*words[0].split(), *words[1:]])
    name = Path(words[0]).name or words[0]
    rest = words[1:]
    nested = _nested_script(name, rest)
    if nested:
        return deny_reason(nested)
    if name == "herdr" and _herdr_prompt(rest):
        return HERDR_PROMPT_REASON
    if name == "collie" and _oversee_send(rest):
        return OVERSEE_WALKY_REASON
    return ""


def _nested_script(name: str, tokens: Sequence[str]) -> str:
    if name == "eval":
        return " ".join(tokens[1:] if tokens[:1] == ["--"] else tokens)
    return _shell_c_script(tokens) if name in _SHELLS else ""


def _shell_c_script(tokens: Sequence[str]) -> str:
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("-") and not token.startswith("--") and "c" in token:
            nxt = index + 1 + int(index + 1 < len(tokens) and tokens[index + 1] == "--")
            return tokens[nxt] if nxt < len(tokens) else ""
        if token == "--" or not token.startswith(("-", "+")):
            return ""
        index += 2 if token in _SHELL_VALUE else 1
    return ""


def _herdr_prompt(tokens: Sequence[str]) -> bool:
    rest = list(tokens)
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag in _HERDR_VALUE and rest:
            rest.pop(0)
    return rest[:2] == ["agent", "prompt"]


def _oversee_send(tokens: Sequence[str]) -> bool:
    rest = list(tokens)
    while rest and rest[0].startswith("-"):
        rest.pop(0)
    if rest[:2] != ["walky", "send"]:
        return False
    from agent_ops import message

    target = message.walky_send_target(rest[2:]).strip()
    if not target:
        return False
    if message.is_oversee_name(target):
        return True
    live, loaded = _live()
    if not loaded and ("/" in target or ":" in target):
        return True
    keys = {target, target.split("#", 1)[0], _pane(target)} - {""}
    return bool(keys & live)


def _pane(address: str) -> str:
    from agent_ops.message_walky import pane_from_address

    return pane_from_address(address)


def _live() -> tuple[set[str], bool]:
    from agent_ops import commands, herdr_panes, message, message_walky

    token = commands.COMMAND_TIMEOUT.set(2.0)
    try:
        found: set[str] = set()
        walky = message_walky
        who = walky.collie_runner()(["walky", "who", "--all", "--json"])
        agents = commands.make_runner("herdr")(["agent", "list"])
        loaded = who.returncode == 0 and agents.returncode == 0
        for row in walky.who_rows(lambda _a: who):
            if walky.walky_is_oversee(row):
                addr = walky.row_address(row)
                pane = message.text_field(row.get("pane_id"))
                found |= {walky.row_name(row), addr, addr.split("#", 1)[0], pane}
                found.add(walky.pane_from_address(addr))
        for row in herdr_panes.herdr_rows(
            lambda _a: agents, ["agent", "list"], "agents"
        ):
            name = message.text_field(row.get("name"))
            if message.is_oversee_name(name):
                found |= {name, message.text_field(row.get("pane_id"))}
        found.discard("")
        return found, loaded
    finally:
        commands.COMMAND_TIMEOUT.reset(token)
