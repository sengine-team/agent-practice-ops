---
kind: plan
status: draft
date: 2026-12-13
last_verified: 2026-12-13
level: I1
---

# Retire rotation's 2-hour sleep by 2027-01-13

By 2027-01-13, `agent-ops oversee --rotate` stops sleeping division desks, so `agent-ops desks sleep` is the only way a desk sleeps.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-13
- **Read when:** changing rotation's idle actions, enabling the desk sleep timer, or deciding which module decides whether a division desk may sleep.
- **Search terms:** rotation sleep, 2h sleep, idle sleep, desk sleep, sleep policy, rotate_policy, IDLE_ROTATE_SECONDS, agent-ops-desk-sleep.timer, leader_guard charter.
- **Relates to:** [desk sleep feature](../features/desk-sleep.md), [rotation policy](../../plugin/scripts/agent_ops/rotate_policy.py) and [rotation](../../plugin/scripts/agent_ops/rotate.py).

## Goal

Two sleep policies exist today. Expert opinion b-20261213-2231-02e3 asked for one owner and for rotation's sleep to retire by 2027-01-13.

- `agent-ops desks sleep`, in `agent_ops.desks`, sleeps a desk after 20 idle minutes by default. It checks for owner questions, unsent input, workers, runs, `int:` tabs, handoffs and inbox. It requires a handoff note, records `desk-sleep` events and leaves a `<short>:ovr-sleeping` tab.
- `agent-ops oversee --rotate`, in `agent_ops.leader_lifecycle`, sleeps a division leader that has sat idle for 2 hours and holds no work. `rotate_policy._idle_action` in `agent_ops.leader_guard` returns `sleep`, and `rotate._apply_one` calls `rotate_herdr.sleep_workspace`. It asks for no handoff note, records no event and leaves the plain workspace label.

Rotation's sleep runs live. On omarchy-main on 2026-12-13, `agent-oversee-rotate.timer` was enabled and ran `oversee --rotate` every 2 hours, last at 16:01 EST. The `agent-ops-tick` timer also runs it, but it had no next run scheduled.

## Architecture

`agent_ops.desks` owns the one sleep policy for division desks. `agent_ops.leader_guard` keeps deciding whether a leader rotates, is nudged or is held, and `agent_ops.leader_lifecycle` keeps rotating and relaunching. No module gains a sleep rule; rotation only loses one.

## Tech Stack

Python, tested with the existing pytest harness and fake Herdr runners. Agent Practice Sprawl budgets apply.

## Global Constraints

- Do not touch a live desk until the owner has turned on the desk sleep timer.
- The general oversee desk never sleeps. Rotation keeps rotating it.

## Steps

1. The owner turns on `agent-ops-desk-sleep.timer` after watching `agent-ops desks sleep --dry-run` on the live desks.
2. `_idle_action` returns `skip` instead of `sleep` for an idle division leader that has no handoff note. Rotation still rotates a leader that has a note and still nudges busy leaders.
3. Delete the `sleep` branch in `rotate._apply_one`, and the word sleep from the rotation docstrings and the `test_rotation_guard.py` sleep test.
4. Drop the 2027-01-13 note from the `agent_ops.leader_guard` and `agent_ops.desks` charters in `agent-practice-sprawl.toml`.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | |
| New external services or daemons | 0 | 0 | 0 | The desk sleep timer already ships, unlinked. |
| New protocols or wire formats | 0 | 0 | 0 | |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines in existing modules | 0 | 0 | 0 | The change only deletes lines, about 6 in `rotate.py` and `rotate_policy.py`. |

## Library search

Not needed: the change deletes code and adds no dependency.

## Open questions

- Should step 2 wait for the timer to run on live desks for a week, or happen as soon as the owner turns it on?
