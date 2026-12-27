---
kind: feature
status: active
date: 2026-12-13
last_verified: 2026-12-27
actors: [human, llm]
surfaces: [cli]
---

# Admit dispatches by RAM and queue the rest

A new worker launches on this machine when free RAM covers the worker plus a small floor, 2 GiB by default. No
dispatch mode needs a CI reserve to start its session: heavy CI and compile steps wait in the agent-practice-builds
build queue, which checks RAM for each job. Otherwise dispatch tries an offload host, and if none has room it queues
the request. The tick launches queued requests by owner priority, then in arrival order. Worker count never limits
local launches.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-27
- **Read when:** a dispatch printed `queued`, a queued worker has not started, or you are tuning `[worker_admission]`
  in host.toml.
- **Search terms:** admission, dispatch queue, queued, priority, aging, MemAvailable, floor_gib, worker_ram_gib,
  reserve_gib, ramp_launches, dispatch-queue list, dispatch-queue cancel, --machine offload.
- **Relates to:** [Offload dispatch](offload-dispatch.md).

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.dispatch-ram-admission` | Launch locally only when MemAvailable minus the new worker still covers the floor. | human, llm | cli |
| `feat.dispatch-queue-drain` | The tick starts queued dispatches by aged priority, then oldest first, and files a brief when one starts or waits over 30 minutes. | llm | cli |
| `feat.dispatch-priority` | Rank repositories and divisions `high`, `normal` or `low` in the Agent Ops config. | human | cli |
| `feat.dispatch-queue-list-cancel` | List queued dispatches with their wait time, or cancel one. | human, llm | cli |

## How to get to it

Build dispatch requires either `--design <repo-relative.md>` or `--scope existing-module-fix|docs-only`. Commit the
nonempty regular Markdown file to the target checkout's build base. The queue rechecks new entries when it drains and
lets older entries through.
RAM admission applies to `--machine local` and `--machine auto`, including a machine selected through
`default_machine`. Interactive dispatches, `--mode release`, `--dry-run`, explicit `--machine offload`, and named
offload hosts skip RAM admission and the queue.

Settings live in `${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml`. Every key is optional:

```toml
[worker_admission]
worker_ram_gib = 0.5       # RAM one new worker is expected to use
floor_gib = 2              # RAM left free after the new and pending workers
pending_window_s = 180     # how long a fresh launch counts against RAM and the ramp
ramp_launches = 2          # most auto launches per host inside pending_window_s; 0 turns it off
```

Admission applies the same rule to every mode: `build`, `investigate`, `review`, `garden`, `docs` and triage
dispatches all start their session on `worker_ram_gib` plus `floor_gib`. Until 2026-12-13 admission also kept a CI
reserve of 16 GiB free, 1 × 11 GiB for one heavy CI run plus a 5 GiB margin. The owner dropped it that day: "the
reserve is for builds". The agent-practice-builds build queue already makes each CI or compile job wait until
`MemAvailable` covers its own estimate, so a session started into that memory cannot push a build into it. The old
keys `reserve_gib`, `reserve_ci_runs`, `reserve_margin_gib` and `[build_queue] reserve_peak_gib` are now ignored by
Agent Ops; delete them from host.toml. The build queue reads `slots`, `default_peak_gib` and `margin_gib` for itself.

The 0.5 GiB worker default follows a measurement on 2026-12-13 on one workstation. The summed PSS of each agent's
process tree, read from `/proc/<pid>/smaps_rollup`, was 0.19 to 0.42 GiB for eight Claude Code workers, mean 0.31
GiB, with at most 0.59 GiB RSS. Five Codex workers used 0.04 to 0.13 GiB. Tools a worker runs, such as a type checker
or a test file, go through the build queue.

Priorities live in the Agent Ops config, `${XDG_CONFIG_HOME:-$HOME/.config}/agent-ops/config.toml`. Keys are
repository directory names or division names. Values are `high`, `normal` or `low`, and anything else is ignored:

```toml
[priority]
data-workbench = "high"
books = "low"
```

A repository's own entry wins, then its division, then the division's parents. Everything else is `normal`.

## Driving it

1. Dispatch a worker. Dispatch reads `MemAvailable` from `/proc/meminfo`. An admitted or queued dispatch prints a
   line naming the RAM numbers; a dispatch that skips admission does not. An unreadable `/proc/meminfo` admits the
   launch and says so on that line. It admits a local launch when `MemAvailable − worker_ram_gib × (1 + pending) ≥
   floor_gib`. Here `pending` counts local launches made inside `pending_window_s`, whose memory may not show in
   `MemAvailable` yet. The count, the decision and the new launch's own stamp happen under one lock on the queue
   file, so two dispatches started together count each other. The stamp is dropped again when the launch fails or
   lands on another host.
2. When local RAM is short and the dispatch is `auto`, dispatch retries as `--machine offload`. That places like
   `auto` but never on this machine, so the usual offload strategy and host caps choose a host.
3. When the dispatch is `local`, or no host has room right now, dispatch queues it. It prints `queued
   q-YYYYMMDD-HHMM-xxxx at position N:` and the RAM numbers. N counts the entries that will start before it, in the
   drain's order. No eligible host also covers an `auto` dispatch that fits in RAM while this machine is over its CPU
   cap. A new dispatch that would launch on this machine also queues while queued work of the same or higher priority
   waits, so equal work cannot jump ahead. An `auto` dispatch that local RAM cannot take is not held behind that
   work; it still tries an offload host. Higher-priority work can start ahead of waiting lower-priority work.
4. Run `agent-ops dispatch-queue list` to see each entry's position, aged priority, wait time, mode, repository,
   division, name, kind and reason. Add `--json` for the full records in the same order.
5. Run `agent-ops dispatch-queue cancel ID` to drop one entry. It exits 1 when the ID is not queued. It also exits 1,
   and leaves the entry, while a drain is launching that entry; stop the worker instead if it starts.
6. The tick drains the queue. `agent-ops-tick.service` runs `agent-ops dispatch-queue drain` right after `agent-ops
   clean --include-done`, so panes closed in that pass free their RAM first. `agent-ops dispatch-queue drain` runs
   the same pass by hand. Nothing else drains it: while `agent-ops-tick.timer` is off, queued entries stay queued, no
   long-wait brief is filed, and every new local dispatch of the same or lower priority queues behind them until
   someone runs the drain by hand.

A drain orders entries by aged priority, then oldest first. Waiting work rises one level for every 30 minutes, so
low-priority work cannot starve. The drain re-runs admission for each entry. An entry that still cannot start stays
queued, and the drain goes on to the next, so a local-only entry short of RAM does not hold back work an offload host
can take. It skips an entry cancelled during the pass.

Before each launch the drain marks the entry `launching` with its process ID and the time, under the queue file's
lock, and removes the entry only after the launch returns. If the tick is killed or crashes in between, the mark
stays. A later drain skips an entry whose launching process is still alive and younger than 10 minutes. It files one
`blocker` brief for an entry whose launching process is gone or older than that, and never relaunches it, since the
worker may already be running. `dispatch-queue list` shows `launching` or `interrupted launch` with the process ID,
and `cancel` drops an interrupted entry. Each started entry gets an `info` brief in its division. An entry whose
launch fails is removed and gets a `blocker` brief that repeats its task, so the leader can dispatch it again. An
entry that has waited more than 30 minutes gets one `info` brief with the cancel command.

A queued entry keeps the original repository, task, mode, design or scope, kind, name, division, model, strength,
effort, machine, workload, GPU flag, plugin profile and `--permissions` override. The permission spec is rebuilt from
the override at launch time. The drain also restores `AGENT_OPS_CODEX_MODELS` from the dispatching shell.

## Gotchas

- Repeat `--supersedes` for each active overlapping dispatch. A closed remote dispatch without a local worktree stops
  blocking admission only after its host confirms the agent is inactive. A completed agent qualifies. An ambiguous
  probe still blocks admission.

Build and garden dispatches skip provisional local launch records with empty agent,
agent kind and pane fields when no worker prompt, worktree record or offload
record exists. An empty record can remain if a launch was interrupted.
After checking that an unbound local dispatch never launched, or that a remote
launch record is closed or incomplete (non-local `machine`, not `launching`,
no worktree record, no active retirement hold, and either remote status `closed`
or `agent_kind` empty/`failed`; `active` remote dispatches are refused), run
`agent-ops dispatch-archive DISPATCH_ID --evidence "Describe what you checked"`.
The command files an info brief in the dispatch's division and moves the
original JSON to `dispatch-archive/` under the Agent Ops state directory.

No host is capped by worker count unless its `[[offload]]` entry sets `max_concurrent_workers` as a ceiling. The
local CPU cap still applies to `--machine auto`, so a fully loaded machine sends work to an offload host. Live free
RAM below a workload's `est_ram_gb` does not exclude the local host from `auto`; RAM admission decides that instead.
How `auto` spreads admitted work across hosts is in [Offload dispatch](offload-dispatch.md).

An `auto` dispatch fails instead of queueing when no host, this machine included, could ever take the workload.
Examples are a GPU workload with no GPU host, or a RAM estimate above every host's `ram_gb`. The error starts `no
offload host can take`. A queued entry therefore always has some host that can take it once that host has room.
During the retry as `offload`, this machine stays on the host list at a zero CPU cap: it is never picked there, but
it still counts as able to take the work later.

Host names `local`, `auto` and `offload` are reserved. The queue file is
`${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/dispatch-queue.json`. When that file cannot be read, is not valid
JSON, or holds an invalid row, the next read moves it to `dispatch-queue.json.corrupt-<unix time>`, files a `blocker`
brief to `oversee` naming that path, and starts an empty queue. Nothing in the bad file is overwritten. A drain holds
`dispatch-queue.drain.lock` in the same folder, and a second drain that finds it held skips.

## Verification

- `plugin/tests/test_dispatch_queue.py` covers reading `worker_ram_gib` and `floor_gib` with the old reserve keys
  ignored, admission with pending launches, every mode starting its session with no CI reserve, the meminfo read,
  queue order and removal, and pending-launch expiry. It also covers the local host ignoring worker count, a short
  local dispatch queueing with its full request, a roomy dispatch launching and counting itself as pending, and new
  dispatches queueing behind older ones. Further cases are the bypass rules, `auto` retrying as `offload`, `offload`
  placement skipping this machine, `auto` queueing when no host fits or the CPU cap blocks this machine, `auto`
  failing when no host could ever take the workload, positions in drain order, a drained entry not being queued
  twice, and drain order. The last group covers the start, failure and long-wait briefs, an entry cancelled
  mid-drain, the launching mark set before each launch, a drain going past a waiting entry, an interrupted launch
  briefed once and never relaunched, a fresh launch skipped, cancel refusing a live launch, a corrupt store and an
  invalid row moved aside with a blocker, the local stamp reserved before launch and dropped on error or another
  host, a short `auto` dispatch offloading past waiting local work, restored shell settings, `offload` as a reserved
  host name, and `dispatch-queue list` and `cancel`. Priority cases cover the `[priority]` lookup order, aging, a
  drain starting higher priority first, and a high-priority dispatch passing waiting low-priority work.
- `plugin/tests/test_host_spread.py` covers the 2 GiB default floor, `floor_gib`, `ramp_launches`, and the local RAM
  cap that leaves only the floor free.
- `plugin/tests/roomy_meminfo.py` gives every other test a large `MemAvailable`, so dispatch tests do not depend on
  the test machine's free RAM.
- A live queued launch from the systemd tick is Unrun (external side effect).
