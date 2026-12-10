---
kind: plan
status: active
date: 2026-12-09
last_verified: 2026-12-09
---
# Overnight gardening: agent-practice-ops

Repo: `/mnt/work/projects/agent-practice-ops`, base `master`. Standing build order
h-20261210-0311-f6e8. The owner is asleep (h-20261210-0312-d65c): never ask the owner; pick the
recommended reversible option, record it, and flag risky items or choices made for the owner in a
`--severity decision` brief titled "Morning review: ..." naming the commit and the exact revert
command. Stop starting work at 02:30 EST. Run gates in the foreground, not in the background.

The one Sprawl fail here is "73 unpushed commits (limit 30)". Pushing waits for the owner, so no
unit fixes it. Two dispatched workers are active in this repo tonight (codex-fallback-land and
clean-bg-wait); leave their worktrees and branches alone.

## Run policy

- max_workers: 1
- allow_proposed_research: no
- allow_proposed_up_to_rev: none
- hard_stops: push, tag, release, publish, pkexec, force-push, deleting unmerged branches, live service restarts, provider reinstall, systemd unit changes

## Units

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| ops-recipes | Turn the repeated ad hoc commands from the garden digest into just recipes: ./plugin/scripts/agent-ops (30 runs) and the recurring python3 -c inspections (about 40 runs; read events.jsonl and adhoc logs under ~/.local/state/agent-ops to see what they inspect, and make recipes for the 3 to 5 most common purposes). Add recipes only. Evidence: just --list shows them and just ci passes. | unassigned | - | yes | `just ci` |
| ops-hygiene | Docs hygiene: run agent-practice-docs check and fix its failures; retire stale handoff and plan docs per doc-retirer; fix broken links; trim AGENTS.md and CLAUDE.md bloat with prune-agent-prose. Evidence: agent-practice-docs check output. | unassigned | ops-recipes | no | `just ci` |
| ops-git-clean | Git cleanup with the git-cleanup skill: 12 branches and 6 worktrees today. Reap only fully merged branches and worktrees of finished dispatches (check ~/.local/state/agent-ops/dispatch-worktrees.json: skip any record with status active or conflict), commit unmerged work to its own branch, never delete WIP branches. Evidence: git-cleanup report before and after. | unassigned | ops-hygiene | no | `just ci` |

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
|---|---|---|---|---|
| New modules or packages | 0 | 0 | 0 | |
| New external services or daemons | 0 | 0 | 0 | |
| New protocols or wire formats | 0 | 0 | 0 | |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines, estimated | 60 | 40 | 0 | justfile recipes |

## Library search

not needed: justfile recipes and docs cleanup only
