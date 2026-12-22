"""Pinned plan batches keep good records when an adjacent record is invalid."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import division_plan_blobs, division_plan_git, division_ready_plan_units
from agent_ops.division_ready_plan_activity import Activity
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def test_repo_scan_batches_receipts_and_reuses_one_plan_blob(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    (repo / "docs" / "plans").mkdir(parents=True)
    head, first, second, blob = "a" * 40, "b" * 40, "c" * 40, "d" * 40
    plan = (
        "---\nstatus: active\n---\n"
        "## Implementation units\n"
        "| id | title | depends_on |\n| --- | --- | --- |\n| prep | Prepare | |\n"
    )
    calls: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    def git(_repo: str, *args: str) -> str | None:
        if args == ("rev-parse", "HEAD"):
            return f"{head}\n"
        if args == ("ls-tree", "-rz", "-r", head, "docs/plans"):
            return (
                f"100644 blob {blob}\tdocs/plans/one.md\0"
                f"100644 blob {blob}\tdocs/plans/two.md\0"
            )
        raise AssertionError(args)

    def batch(_repo: Path, args: Sequence[str], refs: Sequence[str]) -> bytes | None:
        calls.append((tuple(args), tuple(refs)))
        if args == ["cat-file", "--batch"]:
            return b"".join(
                f"{blob} blob {len(plan.encode())}\n".encode() + plan.encode() + b"\n"
                for _ in refs
            )
        if args == [
            "cat-file",
            "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        ]:
            return f"{blob} blob {len(plan.encode())}\n".encode()
        if args == ["cat-file", "--batch-check=%(objectname) %(objecttype)"]:
            return f"{head} commit\n{first} commit\n{second} commit\n".encode()
        if args == ["rev-list", "--stdin", "--max-count=8193"]:
            return b""
        raise AssertionError(args)

    parsed = 0
    original = division_ready_plan_units._contract

    def contract(text: str) -> object:
        nonlocal parsed
        parsed += 1
        return original(text)

    monkeypatch.setattr(division_ready_plan_units, "run_git", git)
    monkeypatch.setattr(division_plan_git, "batch", batch)
    monkeypatch.setattr(division_plan_blobs, "batch", batch)
    monkeypatch.setattr(division_ready_plan_units, "_contract", contract)
    receipts = {
        "docs/plans/one.md": [JsonObject(commit=first)],
        "docs/plans/two.md": [JsonObject(commit=second)],
    }
    result = list(
        division_ready_plan_units._repo_units(repo, Activity([], set()), receipts)
    )
    assert result == [
        f"{repo}/docs/plans/one.md#prep",
        f"{repo}/docs/plans/two.md#prep",
    ]
    assert parsed == 1
    assert calls == [
        (
            ("cat-file", "--batch-check=%(objectname) %(objecttype)"),
            (head, first, second),
        ),
        (("rev-list", "--stdin", "--max-count=8193"), (f"^{head}", first, second)),
        (
            ("cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"),
            (blob,),
        ),
        (
            ("cat-file", "--batch"),
            (blob,),
        ),
    ]


def test_batch_blob_reader_retains_preceding_utf8_plan(
    tmp_path: Path, monkeypatch
) -> None:
    first, second = "a" * 40, "b" * 40
    good = b"---\nstatus: active\n---\n"
    raw = f"{first} blob {len(good)}\n".encode() + good + b"\n"
    raw += f"{second} blob 1\n\xff\n".encode()

    def batch(_repo: Path, args: Sequence[str], refs: Sequence[str]) -> bytes:
        if args == [
            "cat-file",
            "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        ]:
            return b"".join(
                f"{blob} blob {len(good) if blob == first else 1}\n".encode()
                for blob in refs
            )
        return raw

    monkeypatch.setattr(division_plan_git, "batch", batch)
    monkeypatch.setattr(division_plan_blobs, "batch", batch)
    assert division_plan_git.blob_texts(
        tmp_path, {"one.md": first, "two.md": second}
    ) == {"one.md": (first, good.decode())}


def test_plan_paths_with_newlines_still_send_only_blob_ids(
    tmp_path: Path, monkeypatch
) -> None:
    blob = "a" * 40
    plan = "docs/plans/line\nbreak.md"
    raw = f"{blob} blob 1\nX\n".encode()
    seen: list[str] = []

    def batch(_repo: Path, args: Sequence[str], refs: Sequence[str]) -> bytes:
        seen.extend(refs)
        if args == [
            "cat-file",
            "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        ]:
            return f"{blob} blob 1\n".encode()
        return raw

    monkeypatch.setattr(division_plan_git, "batch", batch)
    monkeypatch.setattr(division_plan_blobs, "batch", batch)
    listed = division_plan_git.plan_blobs(f"100644 blob {blob}\t{plan}\0")
    assert division_plan_git.blob_texts(tmp_path, listed) == {plan: (blob, "X")}
    assert seen == [blob, blob]


def test_failed_batch_is_split_without_losing_the_other_plan(
    tmp_path: Path, monkeypatch
) -> None:
    first, second = "a" * 40, "b" * 40

    def batch(_repo: Path, args: Sequence[str], refs: Sequence[str]) -> bytes | None:
        if args == [
            "cat-file",
            "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        ]:
            return b"".join(f"{blob} blob 1\n".encode() for blob in refs)
        if len(refs) == 2:
            return None
        return f"{refs[0]} blob 1\nX\n".encode() if refs[0] == first else None

    monkeypatch.setattr(division_plan_git, "batch", batch)
    monkeypatch.setattr(division_plan_blobs, "batch", batch)
    assert division_plan_git.blob_texts(
        tmp_path, {"one.md": first, "two.md": second}
    ) == {"one.md": (first, "X")}


def test_overflow_reachability_uses_exact_positive_fallback(
    tmp_path: Path, monkeypatch
) -> None:
    head, reachable, divergent = "a" * 40, "b" * 40, "c" * 40

    def batch(_repo: Path, args: Sequence[str], _refs: Sequence[str]) -> bytes:
        if args == ["cat-file", "--batch-check=%(objectname) %(objecttype)"]:
            return f"{head} commit\n{reachable} commit\n{divergent} commit\n".encode()
        return (f"{divergent}\n" * 8193).encode()

    monkeypatch.setattr(division_plan_git, "batch", batch)
    monkeypatch.setattr(division_plan_blobs, "batch", batch)
    monkeypatch.setattr(
        division_plan_git,
        "_exact_on_head",
        lambda _repo, _head, commits: frozenset(commits),
    )
    assert division_plan_git.on_head(tmp_path, head, [reachable, divergent]) == {
        reachable
    }


def test_contract_cache_skips_second_blob_read(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "docs" / "plans").mkdir(parents=True)
    head, blob = "a" * 40, "b" * 40
    text = "---\nstatus: active\n---\n"
    reads = 0

    def git(_repo: str, *args: str) -> str | None:
        if args == ("rev-parse", "HEAD"):
            return f"{head}\n"
        return f"100644 blob {blob}\tdocs/plans/one.md\0"

    def read(_repo: Path, _plans: dict[str, str]):
        nonlocal reads
        if _plans:
            reads += 1
            yield "docs/plans/one.md", blob, text

    cache = division_plan_git.BlobCache(1)
    monkeypatch.setattr(division_ready_plan_units, "_CONTRACTS", cache)
    monkeypatch.setattr(division_ready_plan_units, "run_git", git)
    monkeypatch.setattr(
        division_ready_plan_units.division_plan_git, "on_head", lambda *_: frozenset()
    )
    monkeypatch.setattr(
        division_ready_plan_units.division_plan_git, "iter_blob_texts", read
    )
    assert (
        list(division_ready_plan_units._repo_units(repo, Activity([], set()), {})) == []
    )
    assert cache.get(blob) is not None
    assert (
        list(division_ready_plan_units._repo_units(repo, Activity([], set()), {})) == []
    )
    assert reads == 1
