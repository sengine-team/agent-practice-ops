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

import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, cast

from agent_ops import hosts_chain, hosts_paths, hosts_report
from agent_ops.decide import Decision, Event, Kind
from agent_ops.gates import gate_name, git_root
from agent_ops.hosts_chain import git_subcommand
from agent_ops.hosts_report import GIT_READS, UNSAFE_SHELL

commits = hosts_chain.commits
drain_chain = hosts_chain.drain_chain
shell_paths = hosts_paths.shell_paths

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
    tool_id: str = ""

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
        tool_id=_text(_get(payload, "tool_use_id", "tool_call_id", "toolCallId")),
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


def _sha256(text: str) -> str:
    """The digest of ``text``. Runs on every tool call, so it uses CPython's own
    SHA-2, as ``random`` does: ``hashlib`` loads OpenSSL, 3 MiB."""
    if TYPE_CHECKING:
        from hashlib import sha256
    else:
        try:
            from _sha2 import sha256
        except ImportError:
            from hashlib import sha256
    return sha256(text.encode()).hexdigest()


def _input_hash(tool_input: Mapping[str, object]) -> str:
    text = json.dumps(tool_input, sort_keys=True, default=str)
    return _sha256(text)[:16]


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
    return _sha256(text)[:16]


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


def deny_text(
    run_id: str, reason: str, report: str, *, resume: str = "The owner resumes it. "
) -> str:
    return (
        f"Run {run_id} paused: {reason.rstrip('.')}. Write what you finished, "
        f"what is left, and what you need to {report}, then stop. "
        f"{resume}Edit only that file or append with this single "
        "command. Replace the placeholder and run checks separately.\n"
        f"cat >> {shlex.quote(report)} <<'HANDOFF'\n[handoff]\nHANDOFF"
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


_PLAIN_READERS = frozenset({"cat", "head", "tail", "ls", "grep", "wc"})
_SED_PRINT = re.compile(r"(?:\d+|\$)(?:,(?:\d+|\$))?p")
# Only a quoted delimiter: the shell expands nothing in the body and never
# joins its lines, so the body is plain data that ends at the exact tag line.
_HEREDOC = re.compile(
    r"^(?P<cmd>.*?)\s*<<(?P<dash>-?)\s*(?P<quote>['\"])"
    r"(?P<tag>[A-Za-z_][A-Za-z0-9_]*)(?P=quote)\s*$"
)
_GIT_SAVES = frozenset({"add", "commit"})
_GIT_RESTORERS = frozenset({"checkout", "restore", "rm", "clean", "stash"})
_STORE_PIECES = (
    "state/agent-ops",
    "agent-ops/runs",
    ".git/agent-ops",
    "approval.json",
    "units.json",
    "done.json",
)


def _plain_words(command: str) -> list[str] | None:
    """The words of one plain command: no chain, pipe, redirect or substitution."""
    if UNSAFE_SHELL.search(command) or "|" in command:
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    return words or None


def read_only_command(command: str) -> bool:
    """Whether a shell command only reads. Conservative: unsure means no."""
    if not command.strip() or UNSAFE_SHELL.search(command):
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
    return (
        name == "git"
        and bool(args)
        and args[0] in GIT_READS
        and not any(arg.startswith("--output") for arg in args)
    )


def report_write_command(
    command: str, allow_paths: Sequence[str], cwd: str = ""
) -> bool:
    """Whether a shell command only writes one allowed path."""
    lines = command.split("\n")
    here = _HEREDOC.fullmatch(lines[0]) if len(lines) > 1 else None
    words = hosts_report.scan_words(here.group("cmd") if here else command)
    if words is None or len(words) < 3:
        return False
    *head, (_, is_op), (target, target_op) = words
    if not is_op or target_op or any(redirect for _, redirect in head):
        return False
    name = head[0][0] if head else ""
    args = [text for text, _ in head[1:]]
    if not hosts_report.writer_allowed(name, args, heredoc=here is not None):
        return False
    if here is not None and not hosts_report.heredoc_ok(
        lines, here.group("tag"), dash=bool(here.group("dash"))
    ):
        return False
    return hosts_report.is_allowed_target(target, cwd, allow_paths)


def save_command(command: str) -> bool:
    """Whether a shell command is one plain ``git add`` or ``git commit``."""
    words = _plain_words(command)
    return (
        words is not None
        and len(words) >= 2
        and words[0] == "git"
        and words[1] in _GIT_SAVES
    )


def restores(command: str) -> bool:
    """Whether a shell command is one plain way to put files back."""
    words = _plain_words(command)
    if words is None:
        return False
    return words[0] == "rm" or (
        words[0] == "git" and git_subcommand(words[1:]) in _GIT_RESTORERS
    )


def repo_target(path: str) -> str | None:
    """A repo-relative path with no absolute location or parent segment."""
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts:
        return None
    text = pure.as_posix()
    return text or None


def restore_targets(command: str, base: str, *, clean: bool = True) -> list[str] | None:
    """Literal paths a plain Git restore writes from ``base``, else None.

    ``git clean -f`` is included only when ``clean`` is true. It removes
    untracked paths; it does not put a tracked file back to ``base``.
    """
    words = _plain_words(command)
    if not words or "--" not in words:
        return None
    marker = words.index("--")
    prefix, targets = words[:marker], words[marker + 1 :]
    source = f"--source={base}"
    checkout = prefix == ["git", "checkout", base]
    restore = prefix[:2] == ["git", "restore"] and sorted(prefix[2:]) == sorted(
        (source, "--staged", "--worktree")
    )
    if not (
        (checkout or restore or (clean and prefix == ["git", "clean", "-f"]))
        and targets
        and all(re.fullmatch(r"[\w./ -]+", path) for path in targets)
    ):
        return None
    return targets


def config_restore(command: str, base: str, dirty: Sequence[str]) -> bool:
    """Allow a literal Git restore of named dirty paths from the recorded base."""
    targets = restore_targets(command, base)
    return targets is not None and all(path in dirty for path in targets)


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


def names_store(
    command: str, stores: Sequence[str], report: str = "", cwd: str = ""
) -> bool:
    """Whether a shell command may write an agent-ops store. Unsure means yes."""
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


def head_restore_paths(call: HookInput) -> list[str] | None:
    """Repo paths a shell PreToolUse restores from HEAD; None if any is unclear."""
    if call.name != "PreToolUse" or not call.is_shell:
        return None
    targets = restore_targets(call.command, "HEAD", clean=False)
    if not targets:
        return None
    plain = [repo_target(path) for path in targets]
    if any(path is None for path in plain):
        return None
    return [path for path in plain if path is not None]


def unchanged_trees(names: list[str], differed: set[str]) -> frozenset[str]:
    """Names whose file or directory has no path in ``differed``."""
    return frozenset(name for name in names if _tree_same(name, differed))


def _tree_same(name: str, differed: set[str]) -> bool:
    prefix = f"{name}/"
    return not any(path == name or path.startswith(prefix) for path in differed)
