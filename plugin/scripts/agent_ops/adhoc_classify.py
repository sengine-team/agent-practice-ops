"""Classify and redact ad-hoc shell commands and blocked-prompt excerpts."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

_SAMPLE_MAX = 240
_SEGMENT_SEP = frozenset({"&&", "||", ";", "\n"})
_SEGMENT_TOKEN = re.compile(
    r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|&&|\|\||[;\n]|[^'"\\&|;\n]+|."""
)
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(authorization\s*:\s*)\S+(?:\s+\S+)?"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(bearer\s+)\S+"), r"\1<REDACTED>"),
    (
        re.compile(
            r"(?i)\b((?:token|password|passwd|secret|api[_-]?key)\s*[=:]\s*)\S+"
        ),
        r"\1<REDACTED>",
    ),
    (re.compile(r"(-u\s+|--user(?:\s+|=))\S+:\S+"), r"\1<REDACTED>"),
)
_HTTP_TOOLS = frozenset({"curl", "wget", "http"})
_REMOTE_TOOLS = frozenset({"ssh", "scp", "rsync"})
_INLINE_TOOLS = frozenset(
    {"python", "python3", "bash", "sh", "zsh", "node", "perl", "ruby"}
)
_CONTAINER_TOOLS = frozenset({"docker", "podman"})
_CONTAINER_RO = frozenset(
    {"ps", "images", "logs", "inspect", "version", "info", "stats"}
)
_SYSTEMCTL_MUTATE = frozenset(
    {
        "start",
        "stop",
        "restart",
        "reload",
        "enable",
        "disable",
        "mask",
        "unmask",
        "daemon-reload",
    }
)
_REPO_SCRIPT_RE = re.compile(r"^(?:\./|tools/|scripts/|bin/)\S+$")
_URL_RE = re.compile(r"https?://[^\s'\"?]+")
_HOST_DEST_RE = re.compile(r"^[A-Za-z0-9._@-]+:[^\s]*$")


@dataclass(frozen=True)
class AdhocMatch:
    """One classified ad-hoc shell command candidate for gardening."""

    category: str
    signature: str
    sample: str


def redact(text: str) -> str:
    """Mask obvious tokens, auth headers, and user:pass credentials."""
    cleaned = text.strip()
    for pattern, repl in _REDACT_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return " ".join(cleaned.split())[:_SAMPLE_MAX]


def _split_words(segment: str) -> list[str]:
    try:
        words = shlex.split(segment)
    except ValueError:
        words = segment.split()
    idx = 0
    while idx < len(words) and _ENV_ASSIGN.match(words[idx]):
        idx += 1
    return words[idx:]


def _http_match(words: list[str]) -> tuple[str, str] | None:
    prog = Path(words[0]).name
    if prog not in _HTTP_TOOLS:
        return None
    method = "GET"
    for i, tok in enumerate(words[1:], start=1):
        if tok in ("-X", "--request") and i + 1 < len(words):
            method = words[i + 1].upper()
        elif tok.startswith("--request="):
            method = tok.split("=", 1)[1].upper()
        elif tok in ("-d", "--data", "--data-raw", "--data-binary", "-F", "--form"):
            method = "POST" if method == "GET" else method
    url = next((m.group(0) for tok in words[1:] if (m := _URL_RE.search(tok))), "")
    return "http-call", f"{prog} {method} {url}".strip()


def _remote_match(words: list[str]) -> tuple[str, str] | None:
    prog = Path(words[0]).name
    if prog not in _REMOTE_TOOLS:
        return None
    target = next(
        (
            tok
            for tok in words[1:]
            if not tok.startswith("-") and (_HOST_DEST_RE.match(tok) or prog == "ssh")
        ),
        "",
    )
    if ":" in target:
        host, rest = target.split(":", 1)
        head = "/".join(rest.split("/")[:2])
        target = f"{host}:{head}" if head else f"{host}:"
    return "remote-op", f"{prog} {target}".strip()


def _script_or_service_match(words: list[str]) -> tuple[str, str] | None:
    head = words[0]
    prog = Path(head).name
    if _REPO_SCRIPT_RE.match(head):
        return "repo-script", head
    if prog in _INLINE_TOOLS and any(tok in ("-c", "-e") for tok in words[1:3]):
        return "inline-script", f"{prog} {redact(' '.join(words[1:]))[:48]}"
    args = [w for w in words[1:] if not w.startswith("-")]
    if args and (
        (prog in _CONTAINER_TOOLS and args[0] not in _CONTAINER_RO)
        or (prog == "systemctl" and args[0] in _SYSTEMCTL_MUTATE)
    ):
        return "service-op", " ".join([prog, *args[:2]])
    return None


_MATCHERS: tuple[Callable[[list[str]], tuple[str, str] | None], ...] = (
    _http_match,
    _remote_match,
    _script_or_service_match,
)


def _split_segments(command: str) -> list[str]:
    """Split a shell command on unquoted ``&&``, ``||``, ``;``, and newlines."""
    segments: list[str] = []
    buf: list[str] = []
    for tok in _SEGMENT_TOKEN.findall(command):
        if tok in _SEGMENT_SEP:
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf.clear()
        else:
            buf.append(tok)
    seg = "".join(buf).strip()
    if seg:
        segments.append(seg)
    return segments


def classify(command: str) -> AdhocMatch | None:
    """Classify ``command`` if any segment is an ad-hoc op worth gardening."""
    if not command.strip():
        return None
    for segment in _split_segments(command):
        words = _split_words(segment)
        if not words:
            continue
        hit = next((m for fn in _MATCHERS if (m := fn(words)) is not None), None)
        if hit is not None:
            return AdhocMatch(hit[0], redact(hit[1]), redact(command))
    return None
