---
Status: active
Owner: ntwest
Created: 2026-12-13
Last verified: 2026-12-13
Kind: issue
Level: I1
---

# Replace wait-for-cpu's poll with a host-wide build queue

`wait-for-cpu` should become a queue with a fixed number of build slots. Jobs run in order of owner priority, then arrival. Each job gets a RAM check, and no timeout runs a job anyway. The change belongs in `agent-practice-builds`, which owns the `wait-for-cpu` script. This request is the draft for that repository. Agent Ops reads only the slot count and per-slot peak, which it uses to size the RAM it keeps free for CI. It also shares the `[priority]` table.

## Agent Index

- **Kind:** issue
- **Status:** active
- **Level:** I1
- **Last verified:** 2026-12-13
- **Request type:** Feature request
- **Request state:** Proposed
- **Priority:** High - the owner asked for it on 2026-12-13, and Agent Ops worker admission already reserves RAM for these slots
- **Requester / source:** the owner, through practice:ovr, in dispatch `d-20261213-1413-4476`
- **Read when:** changing `wait-for-cpu`, sizing build slots on omarchy-main, setting build priority, or tuning the CI RAM reserve that worker admission keeps free.
- **Search terms:** wait-for-cpu, build queue, build slots, flock, priority, aging, CPU gate, MemAvailable, per-repo peak, reserve_peak_gib, build_queue.
- **Relates to:** [Admit dispatches by RAM and queue the rest](../features/dispatch-admission-queue.md).
- **Evidence:** dispatch `d-20261213-1413-4476` measurements below, and the agent-practice-builds wait-for-cpu script, byte-identical to the `wait-for-cpu` on PATH on 2026-12-13.

## Goal

Heavy commands such as `just ci`, `just test`, `just check`, `cargo` builds and `pytest` should run at most N at a time on one host. Higher-priority work goes first, equal work goes in arrival order, and a job starts only when RAM covers its expected peak.

Existing calls must keep working without edits: `wait-for-cpu && just ci`, `wait-for-cpu -- CMD`, and the justfiles that call it. A bare `wait-for-cpu` before a heavy command keeps working too, but it queues that command only when the command runs `wait-for-cpu` itself, as recipes with `_wait-cpu` do. Of the 63 justfiles up to two levels under `/mnt/work/projects` that mention `wait-for-cpu`, 61 define a `_wait-cpu` recipe.

Today `wait-for-cpu` samples `/proc/stat` CPU use over 15 seconds. At 85% or more it polls every 30 seconds, and after 300 seconds it runs the command anyway. It ignores RAM and keeps no order between callers.

## Measurements on omarchy-main

omarchy-main has 28 logical cores and 62.5 GiB of RAM (`MemTotal: 65533388 kB`). At 09:15 EST on 2026-12-13, with one worker running, `MemAvailable` was 43.1 GiB.

Each run ran in its own `systemd-run --user --scope` cgroup. CPU time comes from `cpu.stat`. The cgroup peak is `memory.peak`, which includes page cache the kernel can reclaim. The anonymous peak is the largest `anon` value in `memory.stat`, sampled every second, and is closer to process RSS.

| Command | Wall | CPU time | Average cores | Busiest second | Cgroup peak | Anonymous peak |
| --- | --- | --- | --- | --- | --- | --- |
| `TMPDIR=/var/tmp just ci` in agent-practice-ops | 111 s | 214 s | 1.9 | not sampled | 1.14 GiB | not sampled |
| `just test` in series-engine, first run | 178 s | 832 s | 4.7 | not sampled | 10.90 GiB | not sampled |
| `just test` in series-engine, second run | 184 s | 971 s | 5.3 | 11 cores | 9.45 GiB | 8.36 GiB |

series-engine `just test` runs `pytest -n 8` without the slow, integration and nlp tests: 12,352 passed, 2 skipped, 1 xfailed.

The roughly 13 GiB peak the owner saw likely comes from `just test-all`, which adds model loads. These runs did not reproduce it.

## Proposed defaults

- **Slots: N = 3, chosen on average load.** Three series-engine-sized jobs average about 16 cores, which leaves about 12 of 28 for workers. Four would average about 21 and leave about 7. Both counts burst past 28 cores: three jobs reach about 33 in their busiest second. The optional CPU gate below handles bursts.
- **Per-slot reserve peak: 11 GiB.** It covers both series-engine runs: the first run's 10.90 GiB cgroup peak and the second run's 9.45 GiB cgroup and 8.36 GiB anonymous. The first run's anonymous peak was not sampled, so how much of the 10.90 GiB was page cache is unknown. The 11 GiB reserve is about ten times agent-practice-ops `just ci`. Jobs heavier than that wait for RAM through their own estimate below.
- **Margin: 4 GiB.**
- **Reserve: 3 × 11 + 4 = 37 GiB.** At the 43.1 GiB measured above, about 6 GiB stays free for new local workers. At 1.5 GiB per worker, that is four more local workers before dispatch offloads to Legion or queues.
- **CPU gate: off by default.** When set, a slot starts only while the one-minute load average is below that percentage of the core count. That is a different measure from today's `/proc/stat` utilization over 15 seconds, so a setting of 85 does not behave the same as today's threshold.

## Architecture

`wait-for-cpu` stays the entry point and keeps its flags and exit codes. All logic lives in `scripts/build_queue.py`, standard-library Python. The entry is a few lines that put the script's own folder on `sys.path` and call `build_queue.main`. A second entry, `build-queue`, gives the status view.

### Slots and crash safety

State lives in `${XDG_STATE_HOME:-$HOME/.local/state}/build-queue/`. Slot `k` is the file `slot-k.lock`. A slot is held exactly while some process holds an exclusive `flock` on it, and every check of whether a slot is held is a non-blocking `flock` attempt. The kernel drops the lock when the holder dies, so a crashed holder frees its slot with no cleanup. A held slot also writes `slot-k.json` with the holder PID, anchor PID and start time, repository, priority and command class. That file is for status display only and never decides whether a slot is held.

### Lease anchor

The slot must stay held for the heavy command, which often runs after `wait-for-cpu` has exited. So the lease belongs to an anchor process:

1. When an ancestor is `just`, the anchor is the outermost run of consecutive `just` ancestors. This covers the `_wait-cpu` recipe dependency, where each recipe line runs in its own `sh -c` under one `just`.
2. When the parent is a non-interactive shell started with `-c` whose command text runs more after `wait-for-cpu`, as in `bash -c 'wait-for-cpu && just ci'`, the anchor is that shell.
3. With `wait-for-cpu -- CMD`, CMD runs as a child. The slot is released when the child exits, and `wait-for-cpu` exits with CMD's status. It does not `exec` CMD, so no daemon CMD starts can keep the lock.
4. Otherwise the call is bare: an agent ran `wait-for-cpu` as its own command, or an interactive shell ran it. Anchoring to that parent would hold a slot for the whole session. A bare call waits for its turn, then leaves a claim on the slot for 60 seconds, tied to its parent PID. A later `wait-for-cpu` whose ancestors include that parent takes over the claimed slot, so the claim's slot passes to the agent's next `just` call. An unclaimed claim expires after 60 seconds. A command that never calls `wait-for-cpu` cannot take over the claim. A direct `cargo` or `pytest`, or a recipe without `_wait-cpu`, starts unqueued at once after a bare call. Meanwhile the unused claim keeps its slot idle until it expires.

After it gets a slot, `wait-for-cpu` forks a holder. The holder calls `setsid`, points stdin, stdout and stderr at `/dev/null`, and closes every file descriptor except the slot lock. That way a caller reading a pipe does not wait on it. The holder watches the anchor through a `pidfd` where available. Elsewhere it compares the anchor's start time in `/proc/<pid>/stat` with the one recorded at acquisition, so a reused PID does not keep the slot. Every 2 seconds it adds up `VmRSS` over the anchor's process tree to record the run's peak.

### Re-entry

When an ancestor of the caller anchors a slot whose lock is still held, `wait-for-cpu` returns 0 at once. A stale `slot-k.json` with no lock behind it does not count. `wait-for-cpu && just ci` therefore does not deadlock when `ci` itself depends on `_wait-cpu`.

### Order: priority, then arrival

Each waiter takes a ticket under `queue.lock`. A ticket is a sequence number from `seq` plus the file `waiters/<seq>.json`, and the waiter holds a `flock` on its own ticket file while it waits. A ticket whose lock is free belongs to a dead waiter and is removed, so a reused PID cannot keep a dead waiter at the head.

The ticket records a priority rank, 0 for high, 1 for normal and 2 for low. The rank comes from the `[priority]` table in the Agent Ops config, `${XDG_CONFIG_HOME:-$HOME/.config}/agent-ops/config.toml`. It is looked up by repository directory name, then division, then the division's parents, read from `[divisions].<name>.parent` in the same file. Agent Ops dispatch already sets `AGENT_OPS_REPO` and `AGENT_OPS_DIVISION` in every worker pane. Outside a worker, the repository name is the parent folder of `git rev-parse --git-common-dir`, so a call inside a worktree still finds the main repository's name. Agent Ops `offload_local.repo_name` resolves it the same way.

The order of the queue is aged rank, then sequence number. A ticket rises one level for every 30 minutes it waits, so low-priority builds still run. This matches Agent Ops `priority.rank_for` and `priority.effective`.

Only the first live ticket in that order may take a slot. Waiters check every 2 seconds, which is cheap because each check is a few non-blocking `flock` calls and file reads.

### RAM check

The head ticket starts when `MemAvailable` minus the remaining expected growth of running slots covers its estimated peak. A running slot's remaining growth is its estimate minus its current recorded RSS, and never below zero. This keeps back-to-back starts from overcommitting before earlier jobs reach their peak.

The estimate is per repository root and command class. The class is the recipe name from the `just` ancestor's arguments, such as `ci` or `test`. Failing that, it is the first word of the anchor's command after the shell, such as `cargo` or `pytest`. Otherwise it is `build`. Estimates live in `estimates.json`. When a lease ends, the holder records that run's peak. The estimate is the largest of the last five peaks plus 10%, capped at `MemTotal` minus the margin. A key with no history uses `[build_queue] default_peak_gib`.

Strict order means a heavy job waiting for RAM holds back lighter jobs behind it. That keeps the heavy job from starving. To keep the wait from stalling the host forever, the head starts whenever no slot is held, even if RAM looks short.

### Status and messages

`build-queue status` and `wait-for-cpu --status` print each held slot's holder, repository, priority, command class and time held. They then print each waiter's position, priority, repository and wait time. Both print JSON with `--json`. While waiting, `wait-for-cpu` prints one stderr line a minute with its position and what it waits for: a slot, RAM, or the CPU gate.

### Flags and exit codes

| Flag | New meaning |
| --- | --- |
| `--threshold PCT` | Turns on the load-average CPU gate at PCT for this call. |
| `--window SEC`, `--poll SEC` | Accepted and ignored, so old recipes still parse. |
| `--max-wait SEC` | Ignored without `--fail-on-timeout`, and the job waits for its slot. With `--fail-on-timeout`, the call exits 124 after SEC seconds without running anything, as today. |
| `--no-queue` | New. Runs at once without a slot, for an owner who must bypass the queue. |
| `--status` | New. Prints the status view and exits 0. |

Exit 0 means acquired, re-entered, or claimed, or, with `-- CMD`, CMD's own exit status. Exit 2 is a bad flag. Exit 124 is a `--fail-on-timeout` expiry.

When the state folder cannot be created or written, or `/proc` does not show the caller's ancestors, as in some sandboxes, the call warns once on stderr and runs unqueued. It exits 0, or with CMD's status, rather than blocking every build. Today's exit 1 for unreadable CPU stats then applies only to the CPU gate: with the gate on and `/proc/loadavg` unreadable, the call exits 1.

### Configuration

The host file Agent Ops reads, `${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml`, holds the slot settings:

```toml
[build_queue]
slots = 3
reserve_peak_gib = 10      # read by Agent Ops worker admission
default_peak_gib = 4
cpu_gate_pct = 0           # 0 turns the CPU gate off
```

The owner's priorities live in the Agent Ops config and serve both queues:

```toml
[priority]
book-workbench = "high"    # a repository directory name
books = "low"              # or a division name
```

## Tech Stack

- Python standard library only, at the repository's `requires-python = ">=3.12"`: `fcntl`, `os`, `json`, `pathlib`, `time`, `argparse`, `tomllib`.
- Tests stay in `tests/test_wait_for_cpu.py` under `python3 -B -m unittest`. Replace `WAIT_FOR_CPU_PROC_STAT` with `BUILD_QUEUE_STATE_DIR`, `BUILD_QUEUE_MEMINFO`, `BUILD_QUEUE_LOADAVG` and `BUILD_QUEUE_CONFIG` overrides. Keep `WAIT_FOR_CPU_SLEEP_CMD` and add `BUILD_QUEUE_CLOCK` so timeout and polling tests run fast.
- Ruff and basedpyright already check `scripts/*.py`. Add the extensionless `scripts/wait-for-cpu` and `scripts/build-queue` entries to their includes, and drop `scripts/wait-for-cpu` from the shfmt and shellcheck lists.

## Global Constraints

- Never run a queued job after a timeout. With `--fail-on-timeout`, exit 124 without running it.
- A dead holder or waiter must never block the queue. Slots and tickets rely on `flock`, and anchors are checked by `pidfd` or start time, not by PID alone.
- Do not edit the justfiles that call `wait-for-cpu` or the worker prompts. The Agent Ops worker prompt stays: "Before running heavy build, test, or `just ci` commands when parallel builds may be active, run `wait-for-cpu` (if installed on PATH)." The agent-practice-builds justfile itself does change, for lint lists and installation.
- Agent Ops reads `[build_queue] slots` and `reserve_peak_gib`, and both queues read `[priority]` and `[divisions].<name>.parent`. Rename any of them only in both repositories at once.

## Proposed work in agent-practice-builds

| Step | Files | Depends on | Check |
| --- | --- | --- | --- |
| Slots, tickets, priority order, anchors, holder, RAM check and status | `scripts/build_queue.py` | | `just test` |
| Thin `wait-for-cpu` and `build-queue` entries with the old flags | `scripts/wait-for-cpu`, `scripts/build-queue` | the first step | `just test` |
| Rewrite the wait-for-cpu tests for the queue | `tests/test_wait_for_cpu.py` | the first two steps | `just test` |
| Install both entries and `build_queue.py` together, and update lint lists | the `install-cpu-gate`, `lint` and `lint-py` recipes | the second step | `just ci` |
| Describe the queue in the builds docs and skill | `docs/features/build-tools.md`, the `agent-practice-builds` skill | the first step | `just docs` |

The tests cover:

- priority order, aging, and arrival order within one priority across three waiters;
- a killed holder freeing its slot, and a killed waiter leaving the line;
- re-entry under a held anchor, and a stale `slot-k.json` not counting as held;
- the `_wait-cpu` recipe shape under a `just` ancestor, `bash -c 'wait-for-cpu && just ci'`, and a bare call that claims and then expires;
- the RAM check holding the head and every waiter behind it, and the head starting when no slot is held;
- the CPU gate, `--fail-on-timeout` exiting 124, `--status` output, and an unwritable state folder running unqueued.

## Size estimate

The work adds one module, `scripts/build_queue.py`, which replaces the shell logic in `scripts/wait-for-cpu`. It adds no service: each lease holder is a short-lived child process. The only new file format is the state folder's lock, ticket and estimate files. Expect about 900 lines: 450 for the module, 30 for the entries and 420 for tests. No library is needed, because `fcntl.flock`, `os.pidfd_open` and `/proc` reads from the standard library cover locking and process checks.

## Handoff Target

A build worker in agent-practice-builds, dispatched by practice:ovr after the owner approves this draft. Agent Ops needs no change for the queue itself; the follow-up below is optional.

## Follow-up in Agent Ops

Once slots publish their holders, worker admission can subtract running slots from the reserve: `(slots − held) × reserve_peak_gib + margin`. Without that, admission stays strict while CI runs, because running jobs already lowered `MemAvailable` and the full reserve is still kept free.
