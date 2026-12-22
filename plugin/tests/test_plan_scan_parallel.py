"""Repository scans must overlap and keep receipts tied to the observed head."""

import subprocess
from threading import Barrier

from agent_ops import division_plan_blobs, division_plan_git
from agent_ops import division_ready_plan_units as plans


def test_repo_iterations_overlap_in_stable_order(tmp_path, monkeypatch):
    together = Barrier(2, timeout=4)

    def scan(repo, *_args):
        together.wait()
        yield repo.name

    monkeypatch.setattr(plans, "dispatch_tasks", lambda _: {})
    monkeypatch.setattr(plans, "live_units", lambda _: set())
    monkeypatch.setattr(
        plans.division_ready,
        "direct_repos_map",
        lambda _: {"one": [tmp_path / "b"], "two": [tmp_path / "a"]},
    )
    monkeypatch.setattr(plans, "_repo_units", scan)
    assert list(plans.findings(tmp_path, {}, [])) == ["b", "a"]


def test_duplicate_repo_is_scanned_once_and_last_division_still_owns_it(
    tmp_path, monkeypatch
):
    repo = tmp_path / "shared"
    calls = 0

    def scan(found_repo, *_args):
        nonlocal calls
        calls += 1
        yield f"{found_repo}/docs/plans/one.md#unit"

    monkeypatch.setattr(plans, "dispatch_tasks", lambda _: {})
    monkeypatch.setattr(plans, "live_units", lambda _: set())
    monkeypatch.setattr(
        plans.division_ready,
        "direct_repos_map",
        lambda _: {"one": [repo], "two": [repo]},
    )
    monkeypatch.setattr(plans, "_repo_units", scan)
    found = plans.findings(tmp_path, {}, [])
    assert calls == 1
    assert next(iter(found.values()))[0] == "two"


def test_only_receipts_reachable_from_pinned_commit_count(tmp_path):
    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(tmp_path),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            text=True,
        ).strip()

    git("init", "-q", "-b", "master")
    git("commit", "--allow-empty", "-qm", "one")
    first = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "two")
    pinned = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "three")
    later = git("rev-parse", "HEAD")
    assert division_plan_git.on_head(
        tmp_path, pinned, [first, pinned, later, "a" * 40, "--all", first]
    ) == {first, pinned}


def test_large_plan_stream_and_small_cache_keep_every_unit(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(
            [
                "git",
                "-C",
                str(tmp_path),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
        )

    git("init", "-q", "-b", "master")
    folder = tmp_path / "docs" / "plans"
    folder.mkdir(parents=True)
    for name, count in (("a", 50000), ("b", 1), ("c", 1)):
        text = (
            "---\nstatus: active\n---\n"
            + "This is explanatory text.\n" * count
            + f"## Implementation units\n| id | title |\n| --- | --- |\n| {name} | Build |\n"
        )
        (folder / f"{name}.md").write_text(text, encoding="utf-8")
    git("add", "docs")
    git("commit", "-qm", "plans")
    monkeypatch.setattr(plans, "_CONTRACTS", division_plan_git.BlobCache(1))
    original = division_plan_blobs.chunk_texts

    def small_only(repo, requested, sizes):
        assert (
            sum(sizes[key] for key in requested)
            <= division_plan_blobs.MAX_BLOB_BATCH_BYTES
        )
        return original(repo, requested, sizes)

    monkeypatch.setattr(division_plan_blobs, "chunk_texts", small_only)
    for _ in range(2):
        assert list(plans._repo_units(tmp_path, plans.Activity([], set()), {})) == [
            f"{folder}/{name}.md#{name}" for name in "abc"
        ]
