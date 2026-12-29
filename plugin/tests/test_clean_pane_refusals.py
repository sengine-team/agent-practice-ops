"""Each refusal of the pane-only close, and unreadable brief entries."""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

import pytest
from agent_ops import clean_pane_evidence, cleanup_events
from agent_ops.commands import make_runner
from test_clean_pane_retirement import world

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from test_clean_pane_retirement import World

__all__ = ["world"]

DOUBTS: dict[str, Callable[[World], object]] = {
    "not ready": lambda w: w.herdr.now.update(interactive_ready=False),
    "background work": lambda w: w.herdr.now.update(background_working=True),
    "launch pending": lambda w: w.herdr.now.update(launch_pending=True),
    "changed directory": lambda w: w.herdr.now.update(cwd=str(w.repo)),
    "launching": lambda w: w.launch(launching=True),
}


@pytest.mark.parametrize("case", DOUBTS)
def test_worker_doubt_leaves_the_pane_open(world: World, case: str) -> None:
    _ = DOUBTS[case](world)
    records = world.records()
    assert world.sweep().held_lines
    assert world.herdr.closed_cmds == []
    world.kept(records)


def _tip(world: World, cwd: Path) -> str | None:
    git_run = make_runner("git")
    rec = world.records()[0]
    return clean_pane_evidence.checkout_tip(git_run, rec, (str(cwd),), "")


def test_pane_outside_its_worktree_has_no_tip(world: World) -> None:
    assert _tip(world, world.wt) == world.tip
    assert _tip(world, world.repo) is None


def test_symlinked_worktree_has_no_tip(world: World) -> None:
    real = world.wt.with_name("moved")
    _ = shutil.move(world.wt, real)
    world.wt.symlink_to(real)
    git_run = make_runner("git")
    repair = git_run(["-C", str(world.repo), "worktree", "repair", str(real)])
    assert not repair.returncode
    assert _tip(world, real) is None


@pytest.mark.parametrize("entry", [7, "brief", {}, {"id": "b-x"}])
def test_entry_that_does_not_decode_is_unreadable(world: World, entry: object) -> None:
    assert cleanup_events.briefs_readable(world.state)
    path = world.state / "briefs" / "other.json"
    _ = path.write_text(json.dumps([entry]), encoding="utf-8")
    assert not cleanup_events.briefs_readable(world.state)
