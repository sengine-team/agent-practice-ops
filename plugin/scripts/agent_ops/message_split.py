from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

_ESCAPES = {"\\": "\\", "#": "#", "$": "$", "'": "'", '"': '"', "f": "\f", "n": "\n"}
_ESCAPES.update({"r": "\r", "t": "\t", "v": "\v"})
_SPLIT_SPACE = frozenset(" \t\n\r\v\f")


@dataclass
class _Scan:
    script: str
    environ: Mapping[str, str]
    index: int = 0
    quote: str = ""
    started: bool = False
    done: bool = False
    current: list[str] = field(default_factory=list)
    words: list[str] = field(default_factory=list)


def split_words(script: str, environ: Mapping[str, str] | None = None) -> list[str]:
    env = os.environ if environ is None else environ
    scan = _Scan(script, env)
    while scan.index < len(scan.script) and not scan.done:
        _step(scan)
    _flush(scan)
    return scan.words


def _step(scan: _Scan) -> None:
    char = scan.script[scan.index]
    if scan.quote == "'":
        _single(scan, char)
        return
    if char == "#" and not scan.started and not scan.quote:
        _flush(scan)
        scan.done = True
        return
    if char == "\\" and scan.index + 1 < len(scan.script):
        _escape(scan)
        return
    if char in {"'", '"'}:
        scan.quote = "" if scan.quote == char else scan.quote or char
        scan.started = True
        scan.index += 1
        return
    if char in _SPLIT_SPACE and not scan.quote:
        _flush(scan)
        scan.index += 1
        return
    if char == "$" and scan.script[scan.index : scan.index + 2] == "${":
        _expand(scan)
        return
    scan.current.append(char)
    scan.started = True
    scan.index += 1


def _single(scan: _Scan, char: str) -> None:
    if char == "\\" and scan.index + 1 < len(scan.script):
        nxt = scan.script[scan.index + 1]
        if nxt in {"'", "\\"}:
            scan.current.append(nxt)
            scan.started = True
            scan.index += 2
            return
    if char == "'":
        scan.quote = ""
    else:
        scan.current.append(char)
    scan.started = True
    scan.index += 1


def _escape(scan: _Scan) -> None:
    nxt = scan.script[scan.index + 1]
    if nxt == "c" and not scan.quote:
        _flush(scan)
        scan.done = True
        return
    if nxt == "_" and scan.quote == '"':
        scan.current.append(" ")
        scan.started = True
        scan.index += 2
        return
    if nxt == "_" and not scan.quote:
        _flush(scan)
        scan.index += 2
        return
    scan.current.append(_ESCAPES.get(nxt, nxt))
    scan.started = True
    scan.index += 2


def _flush(scan: _Scan) -> None:
    if scan.started:
        scan.words.append("".join(scan.current))
        scan.current.clear()
        scan.started = False


def _expand(scan: _Scan) -> None:
    end = scan.script.find("}", scan.index + 2)
    if end < 0:
        scan.current.append(scan.script[scan.index])
        scan.index += 1
    else:
        name = scan.script[scan.index + 2 : end]
        value = scan.environ.get(name, "")
        if value:
            scan.current.append(value)
            scan.started = True
        elif scan.quote:
            scan.started = True
        scan.index = end + 1
        return
    scan.started = True
