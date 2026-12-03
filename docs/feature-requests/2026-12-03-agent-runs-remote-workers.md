---
Status: active
Owner: ntwest
Created: 2026-12-03
Last verified: 2026-12-03
Kind: issue
Level: I1
---

# Start agent-runs workers on Legion and basement, including GPU work on Legion

## Agent Index

- **Kind:** issue
- **Status:** active
- **Level:** I1
- **Last verified:** 2026-12-03
- **Request type:** Feature request
- **Request state:** Proposed
- **Priority:** Medium - adds capacity for automatic runs; waits on the agent_runs split
- **Requester / source:** the owner, in an agent-practice-building session on 2026-12-03
- **Read when:** changing `agent-runs spawn`, worker limits, or where an automatic run's units execute.
- **Search terms:** remote worker, machine, legion, basement, spawn, GPU, VRAM, herdr machine, automatic run
- **Relates to:** [Agent Practice Runs](../../README.md)

## Summary

The owner wants automatic runs to use omarchy-legion-laptop and omarchy-basement for small, light units, and Legion's 8 GB GPU for small GPU units. Today `agent-runs spawn` starts every worker in a herdr pane on omarchy-main, so main's CPU and GPU are the only ones a run uses. A unit sent elsewhere frees main for builds, test suites and large GPU work.

## User Need / Problem

- **Who:** the owner, and the orchestrating agent of an automatic run.
- **Current friction:** `spawn.py` has no machine option. Legion sits mostly idle and basement has spare cores, but a run cannot start a worker on either.
- **Desired outcome:** the orchestrating agent starts a light unit on Legion or basement, or a small GPU unit on Legion, and merges its branch on main as it does today.

## Proposed Behavior

- `agent-runs spawn <unit> --machine <name>` starts the worker through herdr's existing machine link (`herdr --machine`), in the machine's workspace for the repository, in a tab of its own.
- The worker works in a clone on that machine and pushes the unit branch to a remote that main can fetch. `agent-runs integrate` fetches it and merges as today. Claims, the ledger and the run record stay on main.
- A unit in the plan's `## Units` table can say where it may run: `main` (default), `light` (any machine), or `gpu-small` with a VRAM estimate in MiB.
- The machines, their worker limits and Legion's GPU limit live in a `[machines]` table in the agent-runs config. The owner decided on 2026-12-03 that the machine pool is agent-runs configuration, not a separate product. Basement's workers run in a systemd scope with a CPU cap and lowest priority, so Jellyfin, Immich and the backup copy are not slowed.
- GPU units on Legion run one at a time, with `prime-run`, and only when the estimate plus a 1024 MiB reserve fits in 8192 MiB. The 1024 MiB reserve matches gpu-task-coordinator's.
- Before spawning, the orchestrating agent checks the machine is reachable, awake and has the run's tools; if not, it keeps the unit on main.

## Acceptance Criteria

1. `agent-runs spawn <unit> --machine legion` starts a worker on Legion whose pushed branch `agent-runs integrate` merges on main. Check: a test with a fake herdr and a local bare remote.
2. A unit marked `main` is refused with `--machine`, and a `gpu-small` unit whose estimate plus 1024 MiB exceeds 8192 MiB is refused for Legion. Check: unit tests.
3. A second worker on a machine at its limit is refused with a message naming the limit. Check: unit tests.
4. A worker on basement runs under a CPU cap. Check: the spawn command it builds includes the scope and cap.

## Non-goals

- Sharing claims or run state between machines; main stays the only writer.
- Pooling model quota. All machines sign in to the same accounts, so remote workers add CPU and GPU, not tokens.
- Large GPU work such as full image generation batches; that stays on main.
- Running workers on omarchy-asus-l203m.

## Constraints / Compatibility

- Wait for roadmap phase 2b, which moves agent-runs into its own repository, `sengine-team/agent-practice-runs` as proposed. This request moves there with it.
- Keep the one-workspace-per-project, one-tab-per-session herdr rule, and `--no-daemon` for Codex.
- Legion's NVIDIA driver is pinned at 610.57.04 because 615.78.08 failed to start the GPU; shared fact `legion-dgpu-init-fails-20261201`.

## Evidence / Examples

Checked over SSH on 2026-12-03, read only:

- Legion: 20 threads, 62 GB RAM with 56 GB free, load 0.16; RTX 3070 Ti Laptop GPU, 8192 MiB, driver 610.57.04. The owner says it rarely runs on battery.
- Basement: 6 cores, 15 GB RAM with 11 GB free, load about 1.15 from its services; no monitor.
- Both have Claude Code, Codex, Grok, herdr and collie. Neither has `just` or `agent-quota`. Legion has an agent-plugins checkout last recorded at `51d71e8`; basement has none.
- Main's herdr already keeps machine links `l-legion` and `s-basement` through `herdr-ssh-keeper`.

## Alternatives Considered

1. **Run each remote worker by hand from a herdr tab.** Works today, but the run's claims, limits and merge queue do not see it.
2. **A shared state store across machines.** More moving parts for one owner; keeping state on main and moving work through git is enough.

## Open Questions

- Basement's CPU cap: one worker at half a core, or two workers.
- Which remote both machines push to: the basement git server or GitHub.
- Whether Legion runs its own gpu-task-coordinator instance or the unit's VRAM estimate is enough.
- Machine setup: install `just`, `agent-quota` and current agent-plugins on both, and confirm each agent's login.

## Handoff Target

When accepted, an implementation plan in agent-runs' own repository, after phase 2b.

## Resolution

_Proposed._
