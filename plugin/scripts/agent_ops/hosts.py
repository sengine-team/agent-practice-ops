"""Translate each host's hook JSON into an ``Event``, and decisions into replies.

The field names and reply shapes come from the 2026-11-23 probe of Claude,
Codex and Grok (the ``tests/fixtures`` payloads). Grok sends most fields twice,
in camelCase and snake_case, so every lookup tries both.

Which hook call counts a tool, so each call is counted once:

- A subagent spawn counts on PreToolUse, so a pause can deny it.
- A gate run (a shell command that ``gates.gate_name`` knows) counts on
  PostToolUse or PostToolUseFailure, because the rule needs its output.
- A file read with line counts (Claude ``Read``, Grok ``read_file``) counts
  after it ran, because only the response says how long the file is. Codex
  reads go through the shell, so rereads are not observed on Codex.
- Every other tool counts on PreToolUse.

Every PostToolUse and PostToolUseFailure also gives the call's ``outcome``, a
hash of its tool, input and output, which the repeat rules compare. A call
already counted before it ran gives a ``result`` event that carries only that.

Owner prompts fail closed: a prompt counts only when it has the shape typed
input has on that host. See ``is_owner_prompt``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from agent_ops.decide import Decision, Event, Kind
from agent_ops.gates import gate_name, git_root

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

Host = Literal["claude", "codex", "grok", "agy"]
HOSTS: tuple[Host, ...] = ("claude", "codex", "grok", "agy")
OUTPUT_LINES = 60

SHELL_TOOLS: Mapping[Host, str] = {
    "claude": "Bash",
    "codex": "Bash",
    "grok": "run_terminal_command",
    "agy": "run_command",
}
SPAWN_TOOLS: Mapping[Host, str] = {
    "claude": "Agent",
    "codex": "collaborationspawn_agent",
    "grok": "spawn_subagent",
    "agy": "invoke_subagent",
}
WRITE_TOOLS: Mapping[Host, frozenset[str]] = {
    "claude": frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"}),
    "codex": frozenset({"apply_patch"}),
    "grok": frozenset({"write", "search_replace"}),
    "agy": frozenset({"write_file", "edit_file"}),
}
READ_TOOLS: Mapping[Host, frozenset[str]] = {
    "claude": frozenset({"Read", "Glob", "Grep"}),
    "codex": frozenset(),
    "grok": frozenset({"read_file", "grep", "list_dir", "glob"}),
    "agy": frozenset({"read_file"}),
}
COUNTED_AFTER: Mapping[Host, str] = {"claude": "Read", "grok": "read_file"}
NOT_OWNER_PREFIXES = ("<", "[", "/loop")
POST_EVENTS = frozenset({"PostToolUse", "PostToolUseFailure"})
TOOL_EVENTS = frozenset({"PreToolUse", *POST_EVENTS})

_PATCH_FILE = re.compile(
    r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+?)\s*$", re.MULTILINE
)
_UNSAFE_SHELL = re.compile(r"[;&<>`\n\r]|\$\(")
_PLAIN_READERS = frozenset({"cat", "head", "tail", "ls", "grep", "wc"})
_GIT_READS = frozenset({"status", "log", "diff", "show"})
_GIT_SAVES = frozenset({"add", "commit"})
_SED_PRINT = re.compile(r"(?:\d+|\$)(?:,(?:\d+|\$))?p")


@dataclass(frozen=True)
class HookInput:
    """The fields of one hook call that agent-ops uses, on any host."""

    host: Host
    name: str
    session_id: str
    cwd: str
    turn: str
    agent_id: str
    tool: str
    tool_input: Mapping[str, object]
    response: Mapping[str, object]
    command: str
    output: str
    failed: bool | None
    prompt: str | None
    subagent: bool
    child_session: str
    cron_prompts: tuple[str, ...] | None
    stop_reason: str
    stop_hook_active: bool = False

    @property
    def is_shell(self) -> bool:
        return self.tool == SHELL_TOOLS[self.host]


# ----------------------------------------------------------------- field reads


def _get(data: Mapping[str, object], *keys: str) -> object:
    for key in keys:
        if key in data:
            return data[key]
    return None


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, dict):
        return {}
    items = cast("dict[object, object]", value)
    return {str(key): item for key, item in items.items()}


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _event_name(value: str) -> str:
    """``pre_tool_use`` (Grok's own key) becomes ``PreToolUse``."""
    if "_" not in value:
        return value
    return "".join(part.capitalize() for part in value.split("_"))


def _crons(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        return None
    prompts: list[str] = []
    for item in cast("list[object]", value):
        prompt = _text(_mapping(item).get("prompt"))
        if prompt:
            prompts.append(prompt)
    return tuple(prompts)


def _tail(text: str) -> str:
    return "\n".join(text.splitlines()[-OUTPUT_LINES:])


def _output(
    host: Host, name: str, payload: Mapping[str, object], raw: object
) -> tuple[str, bool | None]:
    """A tool's output and whether it failed; None when the host can't say."""
    if host == "claude":
        if name == "PostToolUseFailure":
            return _text(payload.get("error")), True
        response = _mapping(raw)
        joined = "\n".join(
            part
            for part in (_text(response.get("stdout")), _text(response.get("stderr")))
            if part
        )
        return (joined or _text(raw)), False
    if host == "grok":
        response = _mapping(raw)
        code = _count(response.get("exit_code"))
        return _text(response.get("output_for_prompt")), (
            None if code is None else code != 0
        )
    if host == "agy":
        err = _text(payload.get("error"))
        return (err, True) if err else ("", False)
    if isinstance(raw, str):
        return raw, None
    return (json.dumps(raw, default=str) if raw is not None else ""), None


def _tool_fields(
    host: Host, payload: Mapping[str, object]
) -> tuple[str, Mapping[str, object], str]:
    if host == "agy":
        tc = _mapping(payload.get("toolCall"))
        args = _mapping(tc.get("args"))
        return _text(tc.get("name")), args, _text(args.get("CommandLine"))
    args = _mapping(_get(payload, "tool_input", "toolInput"))
    return (
        _text(_get(payload, "tool_name", "toolName")),
        args,
        _text(args.get("command")),
    )


def parse(host: Host, payload: Mapping[str, object], event_name: str = "") -> HookInput:
    """Read one hook payload. ``event_name`` (the hook's argument) wins."""
    name = _event_name(
        event_name or _text(_get(payload, "hook_event_name", "hookEventName"))
    )
    if (
        host == "agy"
        and name == "PreInvocation"
        and _count(payload.get("invocationNum")) == 1
    ):
        name = "UserPromptSubmit"
    raw_response = _get(payload, "tool_response", "toolResult")
    tool, tool_input, command = _tool_fields(host, payload)
    output, failed = _output(host, name, payload, raw_response)
    prompt = payload.get("lastUserInput") if host == "agy" else payload.get("prompt")
    session_id = _text(_get(payload, "session_id", "sessionId", "conversationId"))
    subagent = "subagentType" in payload or "subagent_type" in payload
    agent_id = _text(payload.get("agent_id"))
    if host == "grok" and subagent and name != "SubagentStart":
        agent_id = session_id  # a Grok subagent has its own session id
    return HookInput(
        host=host,
        name=name,
        session_id=session_id,
        cwd=_text(payload.get("cwd")),
        turn=_text(_get(payload, "prompt_id", "turn_id", "promptId")),
        agent_id=agent_id,
        tool=tool,
        tool_input=tool_input,
        response=_mapping(raw_response),
        command=command,
        output=_tail(output),
        failed=failed,
        prompt=prompt if isinstance(prompt, str) else None,
        subagent=subagent,
        child_session=_text(_get(payload, "subagentId", "subagent_id")),
        cron_prompts=_crons(_get(payload, "session_crons", "sessionCrons")),
        stop_reason=_text(_get(payload, "reason", "terminationReason")),
        stop_hook_active=_get(
            payload, "stop_hook_active", "stopHookActive", "continuationActive"
        )
        is True,
    )


# ---------------------------------------------------------------- classifying


def is_owner_prompt(
    host: Host, call: HookInput, cron_prompts: Sequence[str] = ()
) -> bool:
    """Whether a prompt was typed by the owner. Anything unclear is not.

    No host marks typed input, so this lists what system prompts look like:
    ``<agent-message``, ``<task-notification>``, ``[walky-talky wt_``,
    ``/loop`` and a cron wake that repeats a prompt from the last Stop's
    ``session_crons``. A Grok subagent's first prompt carries
    ``subagentType``. Codex sends no prompt at all for ``/goal`` or a goal
    continuation, so those never reach here.
    """
    if host not in HOSTS or call.prompt is None:
        return False
    text = call.prompt.strip()
    if not text or text.startswith(NOT_OWNER_PREFIXES):
        return False
    if call.subagent or call.agent_id:
        return False
    return text not in {cron.strip() for cron in cron_prompts}


def read_only_command(command: str) -> bool:
    """Whether a shell command only reads. Conservative: unsure means no.

    Allowed: ``cat``, ``head``, ``tail``, ``ls``, ``grep``, ``wc``, ``rg``
    without ``--pre``, ``sed -n '<range>p'``, and ``git status|log|diff|show``
    without ``--output``, joined only by plain pipes.
    """
    if not command.strip() or _UNSAFE_SHELL.search(command):
        return False
    for segment in command.split("|"):
        try:
            words = shlex.split(segment)
        except ValueError:
            return False
        if not words or not _reads_only(words):
            return False
    return True


def _reads_only(words: list[str]) -> bool:
    name, args = words[0], words[1:]
    if name in _PLAIN_READERS:
        return True
    if name == "rg":
        return not any(arg.startswith("--pre") for arg in args)
    if name == "sed":
        return (
            len(args) >= 2
            and args[0] == "-n"
            and _SED_PRINT.fullmatch(args[1]) is not None
            and not any(arg.startswith("-") for arg in args[2:])
        )
    if name == "git":
        return (
            bool(args)
            and args[0] in _GIT_READS
            and not any(arg.startswith("--output") for arg in args)
        )
    return False


_REPORT_WRITERS = frozenset({"printf", "echo", "cat"})
# Only a quoted delimiter: the shell expands nothing in the body and never
# joins its lines, so the body is plain data that ends at the exact tag line.
_HEREDOC = re.compile(
    r"^(?P<cmd>.*?)\s*<<(?P<dash>-?)\s*(?P<quote>['\"])"
    r"(?P<tag>[A-Za-z_][A-Za-z0-9_]*)(?P=quote)\s*$"
)
_FD_NUMBER = re.compile(r"[0-9]+")
# Outside single quotes the shell would expand, join, glob or comment these.
_LIVE_CHARS = frozenset("$`\\*?[{#")


def _step_quoted(ch: str, quote: str, cur: list[str]) -> str | None:
    """Take one character inside ``quote``; return the quote now open.

    Returns ``None`` when a double-quoted character would be expanded.
    """
    if quote == "'":
        if ch == "'":
            return ""
    elif ch == '"':
        return ""
    elif ch in "$`\\":
        return None
    cur.append(ch)
    return quote


def _scan_words(line: str) -> list[tuple[str, bool]] | None:
    """Split one shell line into ``(text, is_redirect)`` words, or ``None``.

    ``None`` means the line chains, pipes, substitutes, expands, globs, uses
    an fd-numbered or non-plain redirect, or is malformed. Only a ``>`` or
    ``>>`` outside quotes is a redirect word, and no digit-only word may sit
    right before it. Single-quoted text is literal.
    """
    words: list[tuple[str, bool]] = []
    cur: list[str] = []
    live = False  # a word is open, even if empty ('')
    quote = ""

    def flush() -> None:
        nonlocal cur, live
        if live or cur:
            words.append(("".join(cur), False))
        cur, live = [], False

    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            stepped = _step_quoted(ch, quote, cur)
            if stepped is None:
                return None
            quote = stepped
        elif ch in "'\"":
            quote, live = ch, True
        elif ch in _LIVE_CHARS or ch in ";&|<()\n\r":
            return None
        elif ch in " \t":
            flush()
        elif ch == ">":
            flush()
            if words and _FD_NUMBER.fullmatch(words[-1][0]):
                return None
            width = 2 if line.startswith(">>", i) else 1
            words.append((">" * width, True))
            i += width - 1
        else:
            cur.append(ch)
            live = True
        i += 1
    if quote:
        return None
    flush()
    return words


def _heredoc_ok(lines: list[str], tag: str, *, dash: bool) -> bool:
    """Whether the body ends with its delimiter line and nothing follows."""
    body = lines[1:]
    while body and not body[-1]:
        body.pop()
    ends = [
        n for n, text in enumerate(body) if (text.lstrip("\t") if dash else text) == tag
    ]
    return bool(ends) and ends[0] == len(body) - 1


def _is_allowed_target(target: str, cwd: str, allow_paths: Sequence[str]) -> bool:
    """Whether ``target`` is exactly one of ``allow_paths``, with no tricks.

    The target is made absolute against ``cwd`` and may have no ``..``
    component and no ``~`` start. Its parent directory must resolve to the
    allowed path's parent, the file name must match exactly, and an existing
    target may not be a symlink.
    """
    if not target or target.startswith("~"):
        return False
    path = Path(target)
    if not path.is_absolute():
        path = Path(cwd) / path
    if not path.is_absolute() or ".." in path.parts:
        return False
    if not path.name or path.is_symlink():
        return False
    parent = path.parent.resolve()
    return any(
        path.name == full.name and parent == full.parent.resolve()
        for full in (Path(allowed).expanduser() for allowed in allow_paths)
    )


def _writer_allowed(name: str, args: Sequence[str], *, heredoc: bool) -> bool:
    """Whether the command word and its arguments may write a report."""
    if name == "cat":
        return heredoc and not args
    if name not in _REPORT_WRITERS or heredoc:
        return False
    return not (
        name == "echo" and any(re.fullmatch(r"-[a-zA-Z]*e[a-zA-Z]*", a) for a in args)
    )


def report_write_command(
    command: str, allow_paths: Sequence[str], cwd: str = ""
) -> bool:
    """Whether a shell command only writes one allowed path.

    Allowed: ``printf`` or ``echo`` (not ``echo -e``) with plain literal
    arguments and exactly one ``>`` or ``>>`` whose target is last and is in
    ``allow_paths``; and bare ``cat > <path>`` with a quoted heredoc. Chains,
    pipes, substitutions, ``$``, backticks or backslashes outside single
    quotes, globs, fd-numbered or other redirects, a second redirect, ``cat``
    with file arguments, an unquoted heredoc and any other command are
    refused. A quoted heredoc body is data.
    """
    lines = command.split("\n")
    here = _HEREDOC.fullmatch(lines[0]) if len(lines) > 1 else None
    words = _scan_words(here.group("cmd") if here else command)
    if words is None or len(words) < 3:
        return False
    *head, (_, is_op), (target, target_op) = words
    if not is_op or target_op or any(redirect for _, redirect in head):
        return False
    name = head[0][0] if head else ""
    args = [text for text, _ in head[1:]]
    if not _writer_allowed(name, args, heredoc=here is not None):
        return False
    if here is not None and not _heredoc_ok(
        lines, here.group("tag"), dash=bool(here.group("dash"))
    ):
        return False
    return _is_allowed_target(target, cwd, allow_paths)


def save_command(command: str) -> bool:
    """Whether a shell command is one plain ``git add`` or ``git commit``.

    A run that is wrapping up may still commit its last work. No pipes,
    chains, redirects or substitutions.
    """
    if _UNSAFE_SHELL.search(command) or "|" in command:
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return len(words) >= 2 and words[0] == "git" and words[1] in _GIT_SAVES


_CHAIN_JOINERS = frozenset({";", "&&", "||"})
_CHAIN_BANNED_WORDS = frozenset({"-C", "-c"})
_CHAIN_BANNED_PREFIXES = ("--git-dir", "--work-tree", "--namespace", "--output")


def _split_lines(command: str) -> str | None:
    """``command`` with each newline outside quotes turned into ``;``.

    None when a backslash, ``$``, backtick or carriage return appears, or a
    quote is left open.
    """
    if any(ch in command for ch in "\\$`\r"):
        return None
    out: list[str] = []
    quote = ""
    for ch in command:
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "\n":
            ch = ";"
        out.append(ch)
    return None if quote else "".join(out)


def _chain_parts(command: str) -> list[list[str]] | None:
    """The commands of a chain joined by ``;``, ``&&``, ``||`` or newlines.

    None for anything else shell-like: a pipe, ``&``, redirect, subshell,
    substitution, comment, empty part, or a quote left open.
    """
    text = _split_lines(command)
    if text is None:
        return None
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    parts: list[list[str]] = [[]]
    for word in words:
        if set(word) <= _SHELL_PUNCTUATION:
            if word not in _CHAIN_JOINERS or not parts[-1]:
                return None
            parts.append([])
        else:
            parts[-1].append(word)
    return None if not parts[-1] else parts


def _drain_part_ok(words: Sequence[str], *, may_save: bool) -> bool:
    """Whether one chain part is read-only git, a git save, or a release."""
    if words[0] == "git":
        allowed = _GIT_READS | _GIT_SAVES if may_save else _GIT_READS
        return (
            len(words) >= 2
            and words[1] in allowed
            and not any(
                word in _CHAIN_BANNED_WORDS or word.startswith(_CHAIN_BANNED_PREFIXES)
                for word in words[2:]
            )
        )
    return (
        len(words) == 2 and Path(words[0]).name == "agent-ops" and words[1] == "release"
    )


def drain_chain(command: str, *, may_save: bool) -> bool:
    """Whether a shell command is a chain of drain commands. Unsure means no.

    Every part, split on ``;``, ``&&``, ``||`` and newlines, must be
    ``git status|log|diff|show``, ``git add|commit`` (only when ``may_save``)
    or ``agent-ops release``. No git ``-C``, ``-c``, ``--git-dir`` or
    ``--work-tree``, and no pipe, redirect, subshell or substitution.
    """
    parts = _chain_parts(command)
    return parts is not None and all(
        _drain_part_ok(part, may_save=may_save) for part in parts
    )


_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_SHELL_PUNCTUATION = frozenset("();<>|&")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")


def _git_subcommand(words: Sequence[str]) -> str:
    """The subcommand of ``git [options] <subcommand> ...``; empty if none."""
    rest = iter(words)
    for word in rest:
        if word in _GIT_VALUE_OPTIONS:
            _ = next(rest, None)
        elif not word.startswith("-"):
            return word
    return ""


def commits(command: str) -> bool:
    """Whether a shell command runs ``git commit``. Unsure means yes.

    Every command in a chain or pipe counts, after any ``NAME=value``
    prefixes and git's own options, and so does a quoted word that is itself
    a command, as in ``sh -c 'git commit'``.
    """
    if "commit" not in command:
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError:
        return "git" in command
    segment: list[str] = []
    for word in [*words, ";"]:
        if word and set(word) <= _SHELL_PUNCTUATION:
            while segment and _ASSIGNMENT.fullmatch(segment[0]):
                segment = segment[1:]
            if (
                segment
                and Path(segment[0].lstrip("`")).name == "git"
                and _git_subcommand(segment[1:]) == "commit"
            ):
                return True
            segment = []
            continue
        if " " in word.strip() and commits(word):
            return True
        segment.append(word)
    return False


_GIT_RESTORERS = frozenset({"checkout", "restore", "rm", "clean", "stash"})


def _plain_words(command: str) -> list[str] | None:
    """The words of one plain command: no chain, pipe, redirect or
    substitution. None otherwise."""
    if _UNSAFE_SHELL.search(command) or "|" in command:
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    return words or None


def restores(command: str) -> bool:
    """Whether a shell command is one plain way to put files back:
    ``git checkout|restore|rm|clean|stash`` or ``rm`` (plan 2b)."""
    words = _plain_words(command)
    if words is None:
        return False
    if words[0] == "rm":
        return True
    return words[0] == "git" and _git_subcommand(words[1:]) in _GIT_RESTORERS


def config_restore(command: str, base: str, dirty: Sequence[str]) -> bool:
    """Allow a literal Git restore of named dirty paths from the recorded base."""
    words = _plain_words(command)
    if not words or "--" not in words:
        return False
    marker = words.index("--")
    prefix, targets = words[:marker], words[marker + 1 :]
    source = f"--source={base}"
    checkout = prefix == ["git", "checkout", base]
    restore = prefix[:2] == ["git", "restore"] and sorted(prefix[2:]) == sorted(
        (source, "--staged", "--worktree")
    )
    return (
        (checkout or restore or prefix == ["git", "clean", "-f"])
        and bool(targets)
        and all(path in dirty and re.fullmatch(r"[\w./ -]+", path) for path in targets)
    )


def agent_ops_command(command: str) -> bool:
    """Whether a shell command is one plain ``agent-ops ...`` call."""
    words = _plain_words(command)
    return words is not None and Path(words[0]).name == "agent-ops"


def release_command(command: str) -> bool:
    """Whether a shell command is exactly ``agent-ops release``."""
    words = _plain_words(command)
    return (
        words is not None
        and len(words) == 2
        and Path(words[0]).name == "agent-ops"
        and words[1] == "release"
    )


# Path pieces that name the agent-ops stores however the shell spells them.
_STORE_PIECES = (
    "state/agent-ops",
    "agent-ops/runs",
    ".git/agent-ops",
    "approval.json",
    "units.json",
    "done.json",
)


def _argument_paths(word: str, cwd: Path) -> list[str]:
    if not word or set(word) <= _SHELL_PUNCTUATION:
        return []
    if "=" in word and (word.startswith("-") or _ASSIGNMENT.fullmatch(word)):
        word = word.split("=", 1)[1]
    return [str(cwd / word)]


def _literal_paths(words: Sequence[str], cwd: Path) -> list[str]:
    """Interpret literal directory changes in git and nested shell commands."""
    if not words:
        return []
    args = list(words)
    while args[:2] == ["git", "-C"] and len(args) >= 3:
        cwd /= args[2]
        del args[1:3]
    nested: list[str] = []
    if Path(args[0]).name in {"sh", "bash", "dash", "zsh"}:
        index = next(
            (
                i + 1
                for i, opt in enumerate(args[1:-1], 1)
                if opt.startswith("-") and "c" in opt
            ),
            None,
        )
        if index is not None:
            nested = [str(cwd / path) for path in shell_paths(args.pop(index))]
    return nested + [path for word in args for path in _argument_paths(word, cwd)]


def _shell_segments(command: str) -> list[tuple[list[str], str]]:
    lexer = shlex.shlex(
        _split_lines(command) or command, posix=True, punctuation_chars=True
    )
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        words = command.split()
    segments: list[tuple[list[str], str]] = []
    segment: list[str] = []
    for word in [*words, ";"]:
        if word and set(word) <= set(";&|()"):
            segments.append((segment, word))
            segment = []
        else:
            segment.append(word)
    return segments


def shell_paths(command: str) -> list[str]:
    """Find literal shell paths, including redirects, assignments and option values."""
    cwd = Path()
    parents: list[Path] = []
    paths: list[str] = []
    for args, separator in _shell_segments(command):
        paths.extend(_literal_paths(args, cwd))
        if args[:1] == ["cd"] and len(args) >= 2:
            cwd /= args[-1]
        for ch in separator:
            if ch == "(":
                parents.append(cwd)
            elif ch == ")" and parents:
                cwd = parents.pop()
    return paths


def names_store(
    command: str, stores: Sequence[str], report: str = "", cwd: str = ""
) -> bool:
    """Whether a shell command may write an agent-ops store. Unsure means yes.

    A command that only reads, or that only writes the run's ``report``, is
    fine. Any other command that names a store folder, or a piece of a store
    path such as ``units.json`` or ``.git/agent-ops``, is not. The
    ``agent-ops`` command itself names none of them.
    """
    if read_only_command(command):
        return False
    if report and report_write_command(command, [report], cwd):
        return False
    pieces = (*(store for store in stores if store), *_STORE_PIECES)
    if any(piece in command for piece in pieces):
        return True
    # The legacy pane temp directory also contains agent-ops/r-.
    without_tmp_prefix = re.sub(r"""(?<![^\s'"])/tmp/agent-ops/r-""", "", command)
    return "agent-ops/r-" in without_tmp_prefix


def write_paths(call: HookInput) -> tuple[str, ...]:
    """The files a write tool call changes; empty for other tools."""
    if call.tool not in WRITE_TOOLS[call.host]:
        return ()
    if call.host == "codex":  # apply_patch names its files inside the patch
        found: list[str] = []
        for value in call.tool_input.values():
            if isinstance(value, str):
                found.extend(_PATCH_FILE.findall(value))
        return tuple(found)
    path = _text(
        _get(
            call.tool_input, "file_path", "notebook_path", "target_file", "path", "Path"
        )
    )
    return (path,) if path else ()


def is_read(call: HookInput) -> bool:
    """A read tool, or a shell command that only reads."""
    if call.tool in READ_TOOLS[call.host]:
        return True
    return call.is_shell and read_only_command(call.command)


def allowed_while_held(call: HookInput, allow_paths: Sequence[str]) -> bool:
    """A paused run may still read, and write only its own report."""
    if is_read(call):
        return True
    if call.is_shell:
        return report_write_command(call.command, allow_paths, call.cwd)
    written = write_paths(call)
    if not written:
        return False
    allowed = {os.path.normpath(p) for p in allow_paths}
    return all(os.path.normpath(Path(call.cwd) / path) in allowed for path in written)


# ---------------------------------------------------------------------- events


def _input_hash(tool_input: Mapping[str, object]) -> str:
    text = json.dumps(tool_input, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _read_facts(call: HookInput) -> tuple[str, bool, int]:
    """Path, whether the whole file was read, and its line count."""
    if call.host == "claude":
        path = _text(call.tool_input.get("file_path"))
        partial = "offset" in call.tool_input or "limit" in call.tool_input
        total = _count(_mapping(call.response.get("file")).get("totalLines"))
    else:
        path = _text(call.tool_input.get("target_file"))
        content = _mapping(call.response.get("FileContent"))
        partial = (
            content.get("offset") is not None
            or "offset" in call.tool_input
            or "limit" in call.tool_input
        )
        total = _count(content.get("total_lines"))
    if total is None:
        return path, False, 0
    return path, not partial, total


def _mtime(cwd: str, path: str) -> float:
    try:
        return (Path(cwd) / path).stat().st_mtime
    except OSError:
        return 0.0


def _kind(call: HookInput) -> Kind | None:
    host, name = call.host, call.name
    if name == "Stop":
        top_level = not call.agent_id and not call.subagent
        return "turn-end" if top_level and call.stop_reason != "shutdown" else None
    if name not in TOOL_EVENTS or not call.tool:
        return None
    gate = call.is_shell and gate_name(call.command) is not None
    after = name in POST_EVENTS
    if call.tool == SPAWN_TOOLS[host]:
        return "result" if after else "subagent"
    if gate:
        return "gate" if after else None
    if call.tool == COUNTED_AFTER.get(host):
        return "tool" if after else None
    return "result" if after else "tool"


def _outcome(call: HookInput) -> str:
    """A hash of a finished call's tool, input and output; empty before it ran.

    The output is the text the host gave; a response with no text (a Claude
    ``Read``) is hashed whole instead.
    """
    if call.name not in POST_EVENTS:
        return ""
    output = call.output or json.dumps(call.response, sort_keys=True, default=str)
    text = json.dumps([call.tool, _input_hash(call.tool_input), output, call.failed])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def event_from(
    call: HookInput,
    now: float,
    *,
    cron_prompts: Sequence[str] = (),
    session_id: str = "",
) -> Event | None:
    """The event to observe for one hook call, or None when nothing counts."""
    sid = session_id or call.session_id
    if call.name == "UserPromptSubmit":
        if not is_owner_prompt(call.host, call, cron_prompts):
            return None
        return Event("owner-prompt", sid, call.cwd, "", "", "", "", now)
    kind = _kind(call)
    if kind is None:
        return None
    if kind == "turn-end":
        return Event("turn-end", sid, call.cwd, "", "", "", "", now)
    written = write_paths(call)
    path, full_read, total = "", False, 0
    if call.tool == COUNTED_AFTER.get(call.host):
        path, full_read, total = _read_facts(call)
    elif written:
        path = written[0]
    return Event(
        kind=kind,
        session_id=sid,
        cwd=call.cwd,
        tool=call.tool,
        input_hash=_input_hash(call.tool_input),
        output_tail=call.output if kind == "gate" else "",
        subagent_type=_text(call.tool_input.get("subagent_type")),
        now=now,
        path=path,
        total_lines=total,
        full_read=full_read,
        mtime=_mtime(call.cwd, path) if full_read else 0.0,
        failed=call.failed if kind == "gate" else None,
        is_write=bool(written),
        is_read=is_read(call),
        agent_id=call.agent_id,
        gate=(gate_name(call.command) or "") if kind == "gate" else "",
        repo=git_root(call.cwd) if kind == "gate" else "",
        outcome=_outcome(call),
    )


def to_event(
    host: Host,
    payload: Mapping[str, object],
    now: float,
    *,
    cron_prompts: Sequence[str] = (),
) -> Event | None:
    """Map one host payload to an event; None when it counts as nothing."""
    if host not in HOSTS:
        return None
    return event_from(parse(host, payload), now, cron_prompts=cron_prompts)


# ------------------------------------------------------------------- replies


def deny_text(run_id: str, reason: str, report: str) -> str:
    return (
        f"Run {run_id} paused: {reason.rstrip('.')}. Write what you finished, "
        f"what is left, and what you need to {report}, then stop. "
        "The owner resumes it."
    )


def wrap_text(run_id: str, reason: str, report: str) -> str:
    return (
        f"Run {run_id} is past its deadline: {reason.rstrip('.')}. Write what you "
        f"finished, what is left, and what you need to {report}, then stop."
    )


def ended_text(run_id: str, report: str) -> str:
    return (
        f"Run {run_id} has ended. Write what you finished, what is left, and "
        f"what you need to {report} if you have not, then stop."
    )


def plan_text(run_id: str, held: str) -> str:
    """Why a call was refused in a run whose plan does not hold (plan 2b)."""
    return (
        f"Run {run_id}: {held} Until then, only docs/ and .superpowers/ may "
        "change, and nothing may be committed."
    )


def render(host: Host, decision: Decision, event_name: str) -> str:
    """The JSON reply for a decision; empty when the hook allows the call.

    PreToolUse denies anything but ``allow``. Stop stops the agent on
    ``pause`` or ``end``. On ``wrap-up`` every host blocks the stop so the
    agent goes on to write its report (the caller allows it once the report
    exists). ``render_block`` gives the same block for a pause.
    """
    reply: dict[str, object] | None = None
    if event_name == "PreToolUse" and decision.action != "allow":
        if host in ("grok", "agy"):
            reply = {"decision": "deny", "reason": decision.reason}
        else:
            reply = {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": decision.reason,
                }
            }
    elif event_name == "Stop" and decision.action == "wrap-up":
        return render_block(host, decision.reason)
    elif (
        event_name == "Stop"
        and decision.action in ("pause", "end", "wrap-up")
        and host != "agy"
    ):
        reply = {"continue": False, "stopReason": decision.reason}
    return "" if reply is None else json.dumps(reply)


def render_block(host: Host, text: str) -> str:
    """The Stop reply that gives the agent one more pass to write its report.

    Claude, Codex and Grok honour ``decision: block``; Antigravity (``agy``)
    honours ``decision: continue`` and sets ``continuationActive`` on the next
    Stop.
    """
    decision = "continue" if host == "agy" else "block"
    return json.dumps({"decision": decision, "reason": text})
