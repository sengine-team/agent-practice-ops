from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import message, message_expand, message_idle, message_shell

if TYPE_CHECKING:
    from collections.abc import MutableMapping, Sequence

HERDR_PROMPT_REASON = "Use agent-ops message instead of raw herdr agent prompt."
OVERSEE_WALKY_REASON = (
    "Do not WalkyTalky oversee. "
    "Use agent-ops brief add or agent-ops message oversee --kind wake."
)
_SHELLS = frozenset({"ash", "bash", "dash", "ksh", "mksh", "sh", "zsh"})
_HERDR_VALUE = frozenset({"--machine", "--remote", "--remote-keybindings", "--session"})


def deny_reason(command: str, exported: MutableMapping[str, str] | None = None) -> str:
    store: MutableMapping[str, str] = {} if exported is None else exported
    for line in message_idle.logical_lines(command):
        reason = _deny_line(line, store)
        if reason:
            return reason
    return ""


def _deny_line(line: str, store: MutableMapping[str, str]) -> str:
    pending = ""
    for group, sep in message_idle.shell_groups(line):
        expanded = message_expand.expand_line(group, {**os.environ, **store})
        groups = message_shell.command_groups(expanded)
        reason = _deny_groups(groups, store, pending)
        if reason:
            return reason
        _remember_assign(groups, store)
        printed = message_shell.printed_script(groups[0]) if groups else ""
        pending = (printed or pending) if sep == "|" else ""
    return ""


def _deny_groups(
    groups: list[list[str]], store: MutableMapping[str, str], pending: str
) -> str:
    for tokens in groups:
        reason = _deny(tokens, store, pending)
        if reason:
            return reason
    return ""


def _remember_assign(groups: list[list[str]], store: MutableMapping[str, str]) -> None:
    tokens: list[str] = []
    for group in groups:
        tokens.extend(group)
    if not tokens or not all(message_shell.assignment(token) for token in tokens):
        return
    for token in tokens:
        found = message_shell.assignment(token)
        if found is not None:
            store[found[0]] = found[1]


def _deny(
    tokens: Sequence[str], exported: MutableMapping[str, str], stdin: str = ""
) -> str:
    message_idle.remember_export(tokens, exported)
    words = message_shell.ready_command(tokens, {**os.environ, **exported})
    if not words:
        return ""
    name = Path(words[0]).name or words[0]
    rest = words[1:]
    nested = message_idle.nested_script(name, rest) or (
        stdin if name in _SHELLS else ""
    )
    if nested:
        return deny_reason(nested, exported)
    if name == "herdr" and _herdr_prompt(rest):
        return HERDR_PROMPT_REASON
    if name == "collie" and _oversee_send(rest):
        return OVERSEE_WALKY_REASON
    return ""


def _herdr_prompt(tokens: Sequence[str]) -> bool:
    rest = list(tokens)
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag in _HERDR_VALUE and rest:
            rest.pop(0)
    return rest[:2] == ["agent", "prompt"]


def _oversee_send(tokens: Sequence[str]) -> bool:
    if tokens[:2] != ["walky", "send"]:
        return False
    target = message.walky_send_target(tokens[2:]).strip()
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
    from agent_ops import commands, herdr_panes, message_walky

    token = commands.COMMAND_TIMEOUT.set(2.0)
    try:
        found: set[str] = set()
        walky = message_walky
        who = walky.collie_runner()(["walky", "who", "--all", "--json"])
        agents = commands.make_runner("herdr")(["agent", "list"])
        loaded = who.returncode == 0 and agents.returncode == 0
        for row in walky.who_rows(walky.collie_runner()):
            if walky.walky_is_oversee(row):
                address = walky.row_address(row)
                pane = message.text_field(row.get("pane_id"))
                found |= {walky.row_name(row), address, address.split("#", 1)[0], pane}
                found.add(walky.pane_from_address(address))
        rows = herdr_panes.herdr_rows(
            commands.make_runner("herdr"), ["agent", "list"], "agents"
        )
        for row in rows:
            name = message.text_field(row.get("name"))
            if message.is_oversee_name(name):
                found.update({name, message.text_field(row.get("pane_id"))})
        found.discard("")
        return found, loaded
    finally:
        commands.COMMAND_TIMEOUT.reset(token)
