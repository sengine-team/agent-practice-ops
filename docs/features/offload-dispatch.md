---
kind: feature
status: active
date: 2026-12-12
last_verified: 2026-12-28
actors: [human, llm]
surfaces: [cli]
---

# Offload a dispatch to a configured host

List portable offload hosts, estimate the dispatch workload, and place the worker on this machine or a configured host.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-28
- **Read when:** listing offload hosts, toggling a host, cleaning remote workspaces, syncing a warm clone, or
  dispatching with `--machine`.
- **Search terms:** offload, host.toml, offload return, return_ssh_host, main-only, brief relay, branch return,
  peer-ssh, SSH master, --machine, --workload, --gpu, --gpu-gib, --dry-run, least_loaded, ramp, gpu_vram_gb, SSH probe,
  workload class, offload_policy, default_machine, workspace_root, keep_warm_repos, sync_on_dispatch, offload sync,
  commit SHA, protected-config.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.offload-list-status` | List configured hosts, and probe live reachability and headroom. | human, llm | cli |
| `feat.offload-enable-disable` | Turn one named host on or off in the local host file. | human, llm | cli |
| `feat.offload-dispatch-machine` | Estimate the workload, then dispatch to a named host, to `auto`, or by `default_machine`. | human, llm | cli |
| `feat.offload-workspace-cleanup` | Remove clean, merged, expired remote dispatch workspaces. | human, llm | cli |
| `feat.offload-sync` | Fast-forward clean warm base clones to `origin/master`. | human, llm | cli |
| `feat.offload-return` | Bring a remote worker's briefs and committed branch back to this machine and merge it. | human, llm | cli |

## How to get to it

Define hosts in `${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml` under `[[offload]]`. Set `[offload_policy]`
when `--machine auto` should use a strategy other than `least_loaded`, or when omitted `--machine` should default to
`auto`. Then run `agent-ops offload` or `agent-ops dispatch` with `--machine`.

Each host needs `name` and `ssh_host`. Optional fields are `enabled` (default true), `herdr_machine`, `cpu_cores`,
`ram_gb`, `has_gpu` (default false), `gpu_vram_gb`, `max_cpu_pct`, `max_ram_pct`, `max_gpu_pct`, `workload_classes`,
`max_concurrent_workers` (unset means no count ceiling), `repo_root`, `workspace_root`, `workspace_retention_hours`
(default 24), `workspace_max_gb`, `keep_warm_repos` (default true), and `sync_on_dispatch` (default true). Remote
workers never need SSH back to this machine: this machine pulls their briefs and branches over its own SSH master to the
host.

`[offload_policy]` accepts `strategy = "least_loaded"`, `"round_robin"`, or `"local_first"`. A missing table keeps
`least_loaded`. It also accepts `default_machine = "local"` or `"auto"`. A missing host file, a missing
`default_machine`, a host file with no enabled `[[offload]]` entries, or an unreadable host file keeps omitted
`--machine` on `local`. An unknown `default_machine` or `strategy` is refused. Equal-headroom ties and `round_robin`
persist the last chosen name in `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/offload_cursor.json`.

## Driving it

1. Run `agent-ops offload list` to print each host, its enabled state, workload classes, and CPU/RAM caps. Add `--json`
   for the full host record as JSON. Add `--probe` to include live SSH reachability and current CPU/RAM use.
2. Run `agent-ops offload status` for the same list with a live probe. `--json` is supported.
3. Run `agent-ops offload disable NAME` or `agent-ops offload enable NAME` to rewrite `enabled` for that host. Other
   tables in the host file stay in place.
4. Run `agent-ops offload cleanup` to remove clean, merged, expired `dispatch-*` workspaces under each host
   `workspace_root`, or under `repo_root/.worktrees` when `workspace_root` is empty. Add `--dry-run` to list those paths
   and leftover branch names without deleting them. Dirty or unmerged trees stay. Cleanup also deletes leftover merged
   `dispatch/*` branches whose worktree is already gone.
5. Run `agent-ops offload sync` to fast-forward every enabled host that keeps a warm clone. Pass a host name to sync
   only that host. Sync refuses a missing warm clone, a dirty base checkout, a base that is not on `master`, a disabled
   named host, and a named host with `keep_warm_repos = false`. It does not enter, reset, or check out worktrees.
6. Omit `--machine` to use `default_machine`. That stays local unless the host file sets `default_machine = "auto"` and
   at least one `[[offload]]` host is enabled. Pass a configured host name or unique `ssh_host` alias to target a remote
   host. An unknown name is refused before task placement, with the known hosts and aliases listed in the error. Pass
   `--machine local` to force this machine, `--machine auto` to choose among eligible hosts including this machine, or
   `--machine offload` to consider remote hosts for portable work. Local and `auto` dispatches first pass [RAM
   admission](dispatch-admission-queue.md).
7. Pass `--workload CLASS` when the class should differ from `--mode`. The defaults are `build` to `build`,
   `investigate` to `investigate`, `review` to `review`, `garden` to `garden`, and `release` to `build`. Pass `--gpu`
   when the work needs a GPU host, and `--gpu-gib N` with the GPU memory it needs. `--gpu` alone means 6 GiB, and
   `--gpu-gib` alone also marks a GPU need. Either one with no `--workload` sets class `gpu`.
8. Pass `--dry-run` to print the workload estimate and chosen machine without launching a worker. Dry-run still probes
   eligible hosts, including their Agent Ops readiness.

Before launch, the SSH probe checks that the remote host can run `agent-ops brief add --help` and access the brief store
that the dispatching machine will read. `--machine auto` skips a host that fails this check and can still select an
eligible peer or the local machine. `--machine offload` considers remote hosts only. A named host that fails the check,
or automatic placement with no eligible host after a readiness failure, reports one blocker before creating the worker.

Use `agent-ops offload status --json` to see each remote host's `agent_ops_error`. The probe uses the noninteractive SSH
environment. Herdr workers need the same Agent Ops command and brief store in their pane environment.

Dispatch estimates the target repository before it selects a machine. The fingerprint uses the containing Git root.
`Cargo.toml` is a heavy Rust compile. `CMakeLists.txt` or `meson.build` is a heavy C++ compile. `package.json` is
medium-heavy TypeScript or UI work, and Playwright raises the RAM estimate. `pyproject.toml` is light-medium Python. A
docs-only tree is light. Investigate, review, and garden modes stay no-build unless `--workload` is `ci` or `fuzz`. The
estimate records `workload_class`, `needs_build`, `needs_gpu`, `gpu_gib`, `est_ram_gb`, and `cpu_heavy` in the dispatch
metadata and in the dry-run or dispatch summary.

A named host is refused when it is unknown, disabled, missing the requested class, or missing `repo_root` or
`herdr_machine`. It is also refused when it is unreachable, over its CPU, RAM or GPU cap, unfit for the estimate, or
short of GPU memory. A host that sets `max_concurrent_workers` is also refused at that count or with an unknown worker
count; without it, RAM alone admits workers. RAM still free under the host's `max_ram_pct` below `est_ram_gb` is also
refused. Omitted `ram_gb` or `cpu_cores` skip those fitness checks. `--machine auto` skips those hosts, including a host
with an empty `repo_root` or `herdr_machine`, then applies the configured strategy. `local_first` keeps an eligible
local host.

`least_loaded`, the default, spreads workers over this machine and the offload hosts so each one ramps up slowly. Every
candidate is judged against its own limits. This machine's RAM cap is everything but the session floor, so with 64 GiB
and the 2 GiB floor it is 96%. An offload host is admitted while RAM free under its `max_ram_pct` covers `est_ram_gb`
plus `worker_ram_gib` for each recent launch and this one. A host that took `ramp_launches` auto placements, 2 by
default, inside `pending_window_s`, 180 s, waits until the oldest ages out. Among the rest, the host with the fewest
recent placements wins, then the one with the most headroom: the smaller of CPU and RAM percent left under its caps. A
burst of dispatches therefore alternates between hosts, and a quiet stream goes to whichever host has the most room.
Placements are stamped in `offload_launches.json` next to the cursor. When every host is at its ramp, the dispatch
queues and a later drain places it.

GPU work goes by memory. This machine takes any GPU work. An offload host takes GPU work only up to its `gpu_vram_gb`,
and none when that is unset. With the laptop at `gpu_vram_gb = 8`, only work needing more than 8 GiB stays on this
machine. A named host refuses GPU work over its VRAM. Heavy compile, CI, fuzz, and GPU work stays on hosts whose
classes, RAM, CPU, and GPU match the estimate. Lightweight no-build work can spread to smaller hosts. Every successful
auto pick writes the cursor. `--interactive --machine auto` stays on this machine. `--interactive` with a named remote
`--machine` is refused, including on `--dry-run`. A failed placement summary uses `machine=none` when no host was
chosen. `--dry-run` does not write the auto-selection cursor.

When a remote launch proceeds, Herdr calls use `herdr --machine HERDR_MACHINE`. Dispatch resolves the remote warm base
clone over SSH at `<repo_root>/<repo_name>` first (where `<repo_name>` is the local repository's canonical root
directory name) and falls back to `repo_root` itself when `repo_root` is already a top-level Git checkout. When
`keep_warm_repos` is true and no warm clone exists yet on the remote host, dispatch automatically runs `git clone
<remote_url> <repo_root>/<repo_name>` over SSH using the local repository's `origin`, `fork`, `upstream`, or first
configured remote URL. If the repository has no cloneable remote URL, SSH clone fails, or remote workspace setup fails,
dispatch falls back gracefully to launching on `local` instead of failing with exit 2. The
refusals listed under Gotchas do not fall back. When `sync_on_dispatch` is true,
dispatch runs `git fetch --prune` on the resolved warm clone before launch. Offload fetches retry when a parallel fetch
holds a ref lock. The worker directory is the resolved warm clone for a read-only mode with empty `workspace_root`. When
`workspace_root` is set, dispatch creates `workspace_root/dispatch-<id>` with `git worktree add` on branch
`dispatch/<id>`, sharing the warm clone object store. A remote build or release with an empty `workspace_root` uses
`<resolved_warm_clone>/.worktrees/dispatch-<id>`. Workspace create checks out the local HEAD and fetches that commit if
the remote does not have it. Uncommitted files are not copied. A remote host with an empty `repo_root` or
`herdr_machine` is refused. A remote build does not create a local worktree unless it falls back to `local`. Before
starting a remote worker, dispatch writes `prompts/dispatch-<id>.md` locally, copies it over `peer-ssh` to the same path
on the offload host (creating the directory, mode 600), and verifies the remote copy; if copy or verification fails,
dispatch closes the pane, files a blocker brief, and never starts the worker. Otherwise the remote worker receives the
`Read <path> and follow it.` pointer. Local General Staff workspace and overseer-kind lookups stay on this machine's
Herdr.

## Bring remote work back

Garden, local cleanup and tasks that need this machine stay local under automatic placement. A named remote request for
such a task exits with the guard reason. The guard covers release mode, pushes, `pkexec`, `sudo`, `polkit`, host config
(`host.toml`, `~/.config/`, `/etc/`, `systemctl`), tasks that read or update a local handoff by ID (merely citing an
`h-...` handoff ID in text does not keep a dispatch local), and this machine's projects root and Agent Ops state
directory. Phrases such as "do not push" or "never push" do not count as pushing. The RAM gate admits or queues
automatic requests here. Dry runs and live launches show the reason for staying local. Live launches also save it as
`keep_local_reason` in the dispatch record.

Every SSH call from this machine to an offload host goes through `peer-ssh`: the headroom probe, the commit push to
`refs/offload/<commit>` (`GIT_SSH_COMMAND=peer-ssh`, `GIT_SSH_VARIANT=ssh`), the warm-clone and workspace commands,
prompt-file copy and verification, and folder-trust pre-approval. `peer-ssh` only rides an existing master and exits 255
at once without one, so none of these can prompt for a security-key touch.

Before each probe, and again before it prepares a remote workspace, dispatch runs `peer-ssh <ssh_host> true` from this
machine. A host with no live SSH master from this machine is unreachable: the probe is skipped, the error names the
missing master, `--machine auto` passes over the host, and a remote launch falls back to `local` with a note that names
the missing master.

Each remote launch is recorded in `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/offload-returns.json`, and its prompt
is saved in `prompts/dispatch-<id>.md` on both this machine and the offload host. The worker's brief tells it where it
runs, to commit on `dispatch/<id>` for a build, and not to push or SSH back. It tells the worker to report only with
`agent-ops brief add`, because this machine pulls those briefs, and never to use `agent-ops message` or `agent-ops
handoff add` toward this machine, because nothing sent that way arrives. A question goes in a `decision` brief, and the
lead answers by typing into the worker's pane. Briefs the task names by ID are copied into that brief.

Every `agent-ops tick-dispatches` run then reads each active remote dispatch with `peer-ssh`, over this machine's master
to the host. Nothing on the host connects back:

1. It copies the worker's new briefs from the offload host's brief store into this machine's store, once each, with
   `[relayed from <host> brief <id>]` added to the summary. Automatic Stop notices stay behind. The copy keeps the
   remote brief's severity, `work` and `handoff_id`. A relayed `info` brief with `work = "history"` therefore stays a
   quiet result, as it would locally: it does not wake the desk and is acknowledged once its dispatch merges. A relayed
   brief with a `handoff_id` stays linked to that handoff in the brief ledger. The copied completion brief is what lets
   `agent-ops clean` close the remote pane.
2. After a build's `info` gate brief arrives, it fetches `dispatch/<id>` from the remote workspace with
   `GIT_SSH_COMMAND=peer-ssh`, checks that the tip descends from the dispatch base, and checks it out at
   `.worktrees/dispatch-<id>` in this machine's repository. The normal dispatch merge then integrates it in the same
   run, behind the same gate brief, clean-tree and conflict checks as a local worker. The gate brief must be an `info`
   brief that says `gate: pass` and includes `commit: <full SHA>` of the branch tip. A missing or different SHA stays
   unmerged. Any open `decision` or `blocker` brief for the run holds the merge. A diff that touches a protected
   verification path opens a lead `protected-config` hold.
3. A read-only dispatch closes after its first completion brief. A build closes when its newest completion brief is a
   `blocker`, when the branch has no commits, or when the branch does not descend from its base, which also files a
   blocker brief. An active dispatch with no `info` gate after three days closes as expired. An open hold with reason
   `cancelled` or `superseded by <dispatch-id>` stops collection and expiry for that dispatch. An unreachable host
   prints one line and is retried on the next run.

Run `agent-ops offload return DISPATCH_ID` to track a remote dispatch that started before this record existed, then
collect it at once. It reads `machine`, `repo`, `mode` and `agent` from `dispatches/<id>.json` and expects the workspace
at `workspace_root/dispatch-<id>`, or `<repo_root>/<repo>/.worktrees/dispatch-<id>` when `workspace_root` is empty. It
works for a disabled host. It needs an orchestrator session.

For a build that ended on a blocker, `offload return` reports the blocker and saves any commits on the local branch
`offload/<id>` for manual review. This branch stays outside automatic integration even if the blocker has been resolved.
A build without a completion brief stays pending. If the worker made no commits, there is no branch to recover.

A pane ID such as `w5:p1` whose dispatch record names an offload host is resolved on that host's Herdr before this
machine's, because both machines can have a pane with that ID.

## Gotchas

Host names and SSH targets live only in the local host file. The command does not ship a default machine list. Host
names `local`, `auto` and `offload` are reserved.

An empty `workload_classes` list refuses every offload class. A `gpu` class, `--gpu` or `--gpu-gib` also needs `has_gpu
= true`. When `nvidia-smi` reports GPU use and `max_gpu_pct` is set, a host at or over that cap is refused.

The probe runs `peer-ssh` with a five-second connect timeout, after the `peer-ssh <ssh_host> true` master check. It
needs remote `python3`. It reads load, memory, GPU use when `nvidia-smi` is present, and the count of Herdr agents whose
names start with `ao-`. A failed SSH still lists the host as unreachable. If the Herdr agent list cannot be read, status
JSON reports `workers` as null. Dispatch then refuses that host only when it sets `max_concurrent_workers`. Unset CPU
and RAM caps default to 100.

Workspace cleanup never deletes a dirty tree or an unmerged branch. An expired tree is one whose directory mtime is at
least `workspace_retention_hours` old. Cleanup also keeps a tree whose HEAD is not the path-named `dispatch/<id>`
branch, or whose directory is a live process cwd. Cleanup skips deletion when the remote repository has neither `main`
nor `master`. Eligible trees are removed against that integration branch, even when the remote checkout is on another
branch. Cleanup SSHs every configured host, including disabled ones, and stops on the first list, presence-check,
merge-base, or integration-branch probe failure. A size-read failure happens on workspace create, not on cleanup. A host
at `workspace_max_gb` refuses a new workspace after cleanup of eligible trees.

Before launch, dispatch fast-forwards the warm clone's `master` (or `main`) to the merge base of the dispatch base and
this machine's integration branch. A base that has landed here is used exactly; commits that have not landed never move
the remote branch. A dirty clone, one not on that branch, a diverged one, or one where the update would overwrite an ignored file
refuses the launch. So does a workspace whose
`.claude` or `.codex` hook file names a `<ref>:agent_verify/check.py` that Git cannot load there. A refused launch does
not fall back to `local`, and nothing is reset or discarded. A workspace created before a hook refusal is left for
cleanup.

Claude's `Trust this repository?` dialog is answered with its default `No, continue without its permissions`, and only
when the whole dialog is recognized at the end of the screen with the cursor on that row. Agent Ops never chooses Yes on
it. Any other form of the dialog stops the launch with a blocker brief.

Dispatch files a blocker brief whenever a started worker's brief is not confirmed delivered. It separates two cases:

- **Certainly not delivered:** the worker is stopped at a startup prompt, or its pane was closed. The launch is recorded
  as failed. An open pane keeps its agent and pane in the record, so an overlapping dispatch is refused while that agent
  is live. After delivering the brief by hand, run `agent-ops offload return DISPATCH_ID` to collect remote work.
- **Delivery not verified:** the worker may be running. The record keeps its agent, pane and kind, overlapping
  dispatches are refused as for any running worker, and a remote worker's briefs and work are still collected.

In both cases batch output reports `undelivered` while the pane is open. Do not dispatch again without checking it.

Claude Code's permissions documentation lists project hooks as still used in an untrusted folder, so the checker should
run after No. A live test has not confirmed this yet. Its hooks documentation says a hook exit code other than 0 or 2
lets the tool call proceed, which is why an unloadable checker went unnoticed and why dispatch checks it first.

A remote Grok launch that shows a recognized current-directory trust dialog, including the live path, warning, and
version footer, approves that prompt and then sends the brief. A waiting remote dispatch does not send or queue
the brief while the startup prompt remains unanswered. It exits with an error, and answering that prompt later does not
deliver the brief.

`enable`, `disable`, `cleanup`, `sync`, and `dispatch` require an orchestrator session. A dispatched worker cannot
toggle hosts, sync warm clones, or start another dispatch.

Warm-clone dirty checks ignore `.worktrees` and the configured `workspace_root`, so an active dispatch worktree does not
make the base look dirty. Sync still refuses any other dirty path in the base checkout. A dirty worktree keeps its files
and HEAD while the base fast-forwards. `repo_root` must be the warm clone's own top-level checkout. A subdirectory of
another Git repository is refused as a missing warm clone.

Local subdirectory dispatch still uses a worktree of the containing repository. See [Dispatch from a repository
subdirectory](subdirectory-dispatch.md).

Offloaded workers receive the dispatching host's verified Sprawl grants for the selected repository. Agent Ops applies
the same lapse rules as for local workers and binds the exported grants to the remote checkout path.

## Verification

- A disposable CLI fixture listed two hosts, disabled and re-enabled `desk-a`, and refused an unknown name.
- The same fixture refused a disabled named host, a small-RAM host asked for `build`, an unreachable named host, and
  `--machine auto` when every host failed the probe.
- The manual return replay in `plugin/tests/test_offload_return.py` uses local Git repositories. It recovers commits
  from a closed dispatch after its blocker is resolved, checks that the branch stays outside integration, and covers a
  live dispatch and a dispatch with no commits.
- Isolated unit replays live in `plugin/tests/test_offload.py`, `plugin/tests/test_offload_schedule.py`,
  `plugin/tests/test_offload_sync.py`, `plugin/tests/test_offload_default.py`, `plugin/tests/test_host_spread.py`, and
  `plugin/tests/test_offload_return.py`. They cover parsing, toggles, class refusal, auto headroom, scheduling
  strategies, workload estimates, dry-run summaries, dispatch metadata, remote workspace sync, safe cleanup, remote
  `<repo_root>/<repo_name>` lookup over SSH, auto-clone on miss for `origin` and `fork` remotes, graceful local fallback
  on uncloneable repos or clone failure, cross-machine distribution, warm-clone fetch, worktree add, `offload sync`, and
  `default_machine`. `test_offload.py` also covers remote Grok folder-trust approval with brief delivery.
  `test_host_spread.py` covers the burst spread and ramp limit, ranking by headroom under each host's caps, ramp expiry,
  RAM admission without a count cap, the optional count ceiling, GPU placement by memory for auto and named hosts, and
  the `--gpu-gib` flag. `test_offload_return.py` covers main-only routing for every requested host, the `peer-ssh`
  master check from this machine and before each probe, `peer-ssh` on every SSH path to a host, the brief-only reporting
  rule in the remote worker's brief, relaying remote briefs once, returning and merging a remote branch with real Git,
  an unrelated branch, a blocked or read-only remote dispatch, adopting an earlier dispatch, and resolving a remote pane
  before a local pane with the same ID. Live remote Herdr launches and a live the laptop return are Unrun (external
  side-effect; the laptop offload is disabled).
