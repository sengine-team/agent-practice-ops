"""Compare crates.io and PyPI versions without a third-party parser."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import Ecosystem

_PEP = re.compile(
    r"^(?:(?P<epoch>\d+)!)?"
    r"(?P<release>\d+(?:\.\d+)*)"
    r"(?:(?:[._-]?(?P<pre_l>a|b|c|rc))(?P<pre_n>\d*))?"
    r"(?:(?:[._-]?post)(?P<post>\d*))?"
    r"(?:(?:[._-]?dev)(?P<dev>\d*))?"
    r"(?:\+[0-9A-Za-z.]+)?$",
    re.IGNORECASE,
)
_PRE_RANK = {"a": 0, "b": 1, "c": 2, "rc": 2}


def version_order(ecosystem: Ecosystem, left: str, right: str) -> int:
    """Return negative, zero, or positive as ``left`` compares with ``right``."""
    if ecosystem == "crates.io":
        return _semver_order(left, right)
    return _pep_order(left, right)


def _pad(parts: tuple[int, ...], width: int) -> tuple[int, ...]:
    if len(parts) >= width:
        return parts
    return parts + (0,) * (width - len(parts))


def _pad_pair(
    left: tuple[int, ...], right: tuple[int, ...]
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    width = max(len(left), len(right))
    return _pad(left, width), _pad(right, width)


def _missing(left: bool, right: bool) -> int:
    if left and right:
        return 0
    return -1 if left else 1


def _semver_order(left: str, right: str) -> int:
    left_key, right_key = _semver_key(left), _semver_key(right)
    if left_key is None or right_key is None:
        return _missing(left_key is None, right_key is None)
    left_nums, right_nums = _pad_pair(left_key[0], right_key[0])
    return _cmp(
        (left_nums, left_key[1], left_key[2]),
        (right_nums, right_key[1], right_key[2]),
    )


def _pep_order(left: str, right: str) -> int:
    left_key, right_key = _pep_key(left), _pep_key(right)
    if left_key is None or right_key is None:
        return _missing(left_key is None, right_key is None)
    left_nums, right_nums = _pad_pair(left_key[1], right_key[1])
    return _cmp(
        (left_key[0], left_nums, left_key[2], left_key[3], left_key[4]),
        (right_key[0], right_nums, right_key[2], right_key[3], right_key[4]),
    )


def stable_version(ecosystem: Ecosystem, version: str) -> bool:
    """Whether ``version`` is a stable release in ``ecosystem``."""
    if ecosystem == "crates.io":
        body, _, _build = version.partition("+")
        return "-" not in body and bool(re.fullmatch(r"\d+(?:\.\d+)*", body))
    parsed = _PEP.fullmatch(version.strip())
    return parsed is not None and parsed["pre_l"] is None and parsed["dev"] is None


def _cmp(left: tuple[object, ...] | None, right: tuple[object, ...] | None) -> int:
    if left is None or right is None:
        if left is right:
            return 0
        return -1 if left is None else 1
    if left < right:
        return -1
    return int(left > right)


def _semver_key(
    version: str,
) -> tuple[tuple[int, ...], int, tuple[tuple[int, object], ...]] | None:
    body, _, _build = version.partition("+")
    core, sep, pre = body.partition("-")
    if not re.fullmatch(r"\d+(?:\.\d+)*", core):
        return None
    numbers = tuple(int(part) for part in core.split("."))
    if not sep:
        return (numbers, 1, ())
    parts: list[tuple[int, object]] = []
    for item in pre.split("."):
        if not item or not re.fullmatch(r"[0-9A-Za-z-]+", item):
            return None
        parts.append((0, int(item)) if item.isdigit() else (1, item))
    return (numbers, 0, tuple(parts))


def _pep_key(
    version: str,
) -> (
    tuple[int, tuple[int, ...], tuple[int, ...], tuple[int, ...], tuple[int, ...]]
    | None
):
    match = _PEP.fullmatch(version.strip())
    if match is None:
        return None
    release = tuple(int(part) for part in match["release"].split("."))
    pre = match["pre_l"]
    pre_key = (
        (1,) if pre is None else (0, _PRE_RANK[pre.lower()], int(match["pre_n"] or "0"))
    )
    post_key = (0,) if match["post"] is None else (1, int(match["post"] or "0"))
    dev_key = (1,) if match["dev"] is None else (0, int(match["dev"] or "0"))
    return (int(match["epoch"] or "0"), release, pre_key, post_key, dev_key)
