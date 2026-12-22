---
kind: plan
status: partial
created: 2026-12-20
last_verified: 2026-12-21
---

# One release path that puts the same Agent Ops commit on all four machines

<!-- markdownlint-configure-file {"MD013":{"tables":false}} -->

Agent Ops should reach every machine through one command, one bundle and one install layout.
A release is a pinned commit built once into an immutable bundle. The same bundle is
rehearsed in an isolated target for each host, then installed live as a separate step.
Every install writes a receipt to a ledger automatically. That ledger replaces the
hand-written install facts as the source of current state. A drift check flags any host
that is off the release commit, nightly and before dispatch picks a host. All of it lives in
one new module, `agent_ops.release`. This plan is the design only. Each implementation unit
below is its own build dispatch.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Rollout:** Owner design approval and live host rehearsals remain pending. Existing install and release holds remain in force.
- **Read when:** releasing Agent Ops to more than one machine, changing the host-providers
  install layout, reading which commit a host runs, adding a host, rolling a host back, or
  choosing a dispatch host.
- **Search terms:** single release path, fleet release, release bundle, bundle digest,
  install receipt, release ledger, drift check, host drift, rehearse install, isolated
  target, rollback per host, legacy copy, machine-upgrade lock, remote-approval, agent_ops.release charter.

## Why installs drift

Without one release path, each host can run a different commit. An audit found four hosts
in four different states: a current snapshot, an older snapshot without several commands, a
separate legacy copy of unknown revision, and a host with nothing on its PATH.

Three causes stand out. Each install is run by hand on one host. Each install is recorded
by an agent writing a point-in-time fact, so a record can name a commit the host no longer
runs. Nothing checks what a host runs before work is sent there, so a dispatch can fail on
a host without Agent Ops.

The four host names below are examples. `[release_hosts]` in
`~/.config/agent-ops/config.toml` sets the real names, their order and each install layout.

## What the release path guarantees

- **One commit.** A release names one full commit SHA. Every host installs that commit or
  is reported as drifted.
- **One bundle.** The bundle is built once from a clean checkout of that commit. Every host
  installs the same bytes, identified by one digest.
- **One layout.** Every host uses
  `~/.local/share/agent-practices/host-providers/agent-practice-ops/<sha>/`, the layout
  `scripts/install.bash` already writes. The bundle is copied there. Nothing links into a
  git working tree, and no install is editable.
- **Isolated first, live second.** Each host's install is rehearsed in an isolated target
  and must pass before the live install, which is a separate step.
- **Recorded by the tool.** Every rehearsal, install, verify and rollback writes a receipt.
  The ledger built from those receipts is what agents read for current state.
- **Checked continuously.** Drift is detected nightly and at dispatch host selection, not
  found by accident.

## Responsibilities and boundaries

`agent_ops.release` owns the release lifecycle. It does not own the install mechanics on a
single host. Those stay in `scripts/install.bash`, which already builds a snapshot from a
revision, checks it against the committed tree with `tree_digest`, keeps a rollback entry in
`.install-revisions`, and refreshes systemd links. The release module calls that installer;
it does not reimplement it.

| Owner | Owns | Does not own |
| --- | --- | --- |
| `agent_ops.release` (new) | release manifest, bundle build and digest, per-host rehearse, install, verify, rollback orchestration, receipts, ledger, drift report | how one snapshot is laid out on disk, host agent config edits |
| `scripts/install.bash` | snapshot layout, tree digest check, `.install-revisions`, rollback target retention, systemd link refresh | which hosts get a release, receipts, drift |
| `agent_ops.verification` (planned in `docs/plans/2026-12-20-plan-verification.md`) | candidate and live receipts for plan contracts | fleet ordering and recovery |
| update-rollout | the shared machine-upgrade lock at `~/.local/state/update-rollout/update.lock`, reboots | Agent Ops installs |
| remote-approval | routing pkexec and YubiKey prompts to the owner's active seat | deciding whether an install is allowed |
| dispatch host selection | choosing where a worker runs | it reads the drift report; it does not install |

One change to `scripts/install.bash` adds a `--bundle PATH` input. It installs from a prebuilt
bundle instead of building from a local checkout. A `--root PATH` prefix lets a rehearsal
target a disposable home. The rehearsal launcher also isolates the service manager and worker
runtime. Both install inputs keep the existing copy-only behavior.

## The command

One command family covers every host:

```text
agent-ops release build   --commit <sha>
agent-ops release rehearse --release <id> --host <host|all>
agent-ops release install  --release <id> --host <host|all> --delivers <plan|none>
agent-ops release verify   --release <id> --host <host|all>
agent-ops release rollback --host <host> [--to <sha>]
agent-ops release status   [--json]
agent-ops release drift    [--json] [--host <host>]
```

`--host all` walks the fixed install order below and stops at the first failure.
`workstation` runs the command for every host. Remote hosts are reached over the existing
SSH config with ControlMaster, the same path the 2026-12-20 fleet check used.

## Release lifecycle

A release moves through these states. Each step writes a receipt, and a step refuses to run
unless the previous receipt for that host and release says `pass`.

1. **Built.** `release build` takes a full SHA that must be on `origin/master`. It uses
   `git archive` to export that commit into a scratch directory, never a working tree. It
   produces `release-<sha>.tar.zst` and a manifest. The manifest records the commit, bundle
   SHA-256, build time, builder host, and the file list with per-file digests from
   `tree_digest`. The bundle and manifest are stored read-only under
   `~/.local/share/agent-practices/releases/<sha>/`. A rebuild of the same commit must
   produce the same tree digest or the build fails.
2. **Rehearsed.** Run the exact bundle on each named host in the isolated target below.
   Record the host profile, bundle digest, installer and contract identities, representative
   pre-state, and evidence that install, verify and recovery stayed inside the target.
3. **Installed.** Acquire the target's machine-upgrade lock. Recheck owner consent, holds,
   bundle identity, rehearsal freshness and candidate checks. Capture and verify a recovery
   copy of actual pre-state, write a durable pending attempt, and invalidate dispatch
   eligibility before the first live mutation. Abort if any prerequisite fails.
4. **Verified.** Keep the lock through activation, live verification and any recovery.
   On any failure after mutation begins, restore the captured state using the authorized
   recovery actions. Record the observed result before releasing the lock. A standalone
   verify can report current observations but cannot complete a failed or pending attempt.
5. **Current.** Mark the fleet release current only after all four hosts have matching
   terminal verification receipts and current live observations. Until then, show each
   host's observed state and the release in progress.

### Rehearsal on each host

Run the same copied bundle on the actual target host under a disposable container with
its own PID, mount and network namespaces, user D-Bus and systemd user manager. Use a
host-matched distribution, Python, and agent CLI versions. Mount the bundle and fixtures
read-only. Give the container a writable disposable filesystem and a clean environment
with private HOME, XDG config, data, state, cache and runtime directories, and explicit
agent homes. Block access to live homes, sockets, SSH agent, credentials, repos and remote
destinations. If these boundaries or the host profile cannot be provided, fail rehearsal.

Start a private worker runtime and a scratch coordinator and recipient inbox inside that
boundary. Dispatch the no-op worker against a scratch repo and verify its brief in the
scratch inbox. Run real service-manager calls against the private bus. Record the mount,
environment, bus and runtime identities, and compare live file and link fingerprints,
unit state and desk and inbox inventories before and after. Any rehearsal-attributable
live effect fails the attempt.

| Target host | Fixture to seed and restore |
| --- | --- |
| server | Inventory the host first. Exercise a verified-absence fixture for bootstrap, including the non-interactive PATH and required CLIs. If inventory finds an install, also rehearse recovery of that layout. |
| laptop-2 | Seed a laptop-interface copy of unknown revision and the legacy PATH, with the same path precedence as the host. Exercise switching to host-providers and restoring the old resolution. |
| laptop | Seed the existing snapshot and links with no release bundle for the old revision. Include the host's plugin and unit registrations. |
| workstation | Seed the current snapshot, agent hook configurations, and enabled and active units. Exercise restoration with the full set of installed providers. |

### Install order

The order goes from least to most used, so a bad release is caught before it reaches the
machine the owner works on:

1. server, after its first install described below.
2. laptop-2.
3. laptop.
4. workstation.

A failure at any host stops the walk. Hosts already verified keep the new release; the
drift report then shows the fleet split, which is the honest state.

## Receipts and the ledger

Allocate a unique attempt ID and a monotonically increasing target-side sequence per host.
Each immutable JSON receipt records the host identity, sequence, attempt and event IDs, step,
and result. It also records the operator, timestamps, release ID, full commit, bundle digest,
host profile, rehearsal and verification receipt IDs, authority references, and log location.
Live receipts also record the recovery manifest and the observed state before and after each
activation or recovery, including absence where applicable.

Persist each event through a temporary file, sync it, rename atomically and sync the
directory. Import by host and event ID into workstation's append-only ledger under a
ledger lock. An identical replay is a no-op. Conflicting bytes for an ID put the host
into review. Keep the target copy until import is acknowledged. `release status` retries
imports and displays pending and failed attempts.

Reconcile by target-side sequence and attempt transitions, independent of import order.
A sequence gap, missing terminal event, conflicting receipt or unreachable host yields
unknown eligibility. Invalidate cached dispatch results before activation or rollback.
Hold the affected host out of selection until the newest attempt is terminal, all events
are present and a fresh live probe agrees. Read the current rollout marker before using
any cached result. A probe identifies command resolution and bundle and checks the
activation or restored-state fingerprints. A live version answer alone cannot clear an
incomplete attempt. Only a host verified for the applicable release and matching its
observed state is eligible. A failed recovery stays broken pending operator resolution.

Hand-written install facts stop. After the first fleet release is verified, one shared fact
replaces the point-in-time install records with a pointer: "the
current Agent Ops commit per host is `agent-ops release status`". The old facts stay as
history. Agents no longer write per-install facts.

## Post-install verification

Run the install checks in each rehearsal and after each live activation:

- `agent-ops --version --json` reports the release commit and bundle digest.
- `command -v agent-ops` resolves, through the command link, to
  `host-providers/agent-practice-ops/<sha>/plugin/scripts/agent-ops`.
- The installed snapshot's `tree_digest` equals the manifest's.
- Every subcommand in the release manifest's command list answers `--help`. This is the
  check that catches a host missing `pause`, `consolidate` or another command.
- Systemd units the host had enabled before the install still resolve to the new snapshot.
- In rehearsal, run the smoke dispatch entirely inside the disposable runtime. For live
  verification, use an approved scratch repo, worker and test inbox scoped to the attempt.
- Require `plan verify --live` for every contract evaluated before install. The host's
  receipt must match the candidate SHA and contract hashes, agree on shared checks, and
  pass all live checks. A missing receipt or mismatch triggers recovery.

Before activation, fetch origin, prove the candidate reachable from `origin/master`,
and run `plan verify --sha` for every plan and feature contract. Compare against the
latest valid live baseline for that host. Block any regression or unavailable baseline.
For a proven first install record the absence of a baseline. Require explicit
`--delivers <plan>` for each claimed whole plan, or `--delivers none` when none is delivered.
Every declared plan must have all candidate-checkable units shipped. List partial plans
in the approval brief. `none` still requires the candidate, regression and live checks.

## Drift check

`release drift` compares each host's live `--version --json` answer with the current
release. It reports one row per host: expected commit, live commit, live digest, last
receipt, and a verdict of `current`, `drifted`, `unreachable`, `missing`, `pending`, `unknown` or
`broken`.

It runs in two places:

- **Nightly**, as part of the existing maintenance timer. A drifted or missing host raises
  one alert into the agent-practice division with the row.
- **Before dispatch host selection.** Dispatch reads a drift result no older than 15
  minutes only if its host sequence and rollout marker still match, or runs a fresh one. A host that is not `current` is not offered for dispatch,
  and the dispatcher says why. This closes the failure where a data-engine dispatch went
  to a host without Agent Ops.

The drift check is read-only. It never installs or rolls back.

## Rollback

Capture the target's actual pre-state under its lock before activation. Inventory effective and
non-interactive PATH resolution. Also inventory launcher and provider link targets, installer
revision records, snapshot and legacy copy fingerprints, plugin and hook configurations and
registrations, and unit links, enablement and active state. Record absent paths as well. Copy
the bytes needed to restore those surfaces, preserve modes and link targets, and verify the
recovery manifest before allowing the install. Keep recovery files private on the target.

Restore the manifest after a partial install, activation failure or failed live verify.
Restore links, resolution, plugin settings, revision records and unit state, including a
manager reload where required. Remove only entries created by the failed attempt that
the approved recovery manifest names. Probe the restored surfaces against the manifest.
For a bootstrap, verify the previous absence and restored PATH and unit inventory. Write
`rolled-back` only after the comparison passes. Otherwise record `broken`, file a blocker
and stop automated host actions.

`release rollback --host <host>` restores the recorded pre-state. An explicit `--to <sha>`
selects a retained release and follows the same authority, verification and recovery gates
as an install. A prior version can be restored from verified retained snapshot bytes or
the legacy copy even when it has no release bundle. Pin every artifact referenced by an
open attempt, applicable approval, or retained recovery manifest, including copies,
configuration and bundles beyond the normal five-release retention window. Prune only
unreferenced artifacts under verified cleanup authority.

## Shared locks and approvals the path reuses

- **Machine-upgrade lock.** The live install and rollback steps take
  `~/.local/state/update-rollout/update.lock` on the target host, the same lock every
  machine-mutating upgrade uses. Keep it through capture, activation, verification and
  recovery, including failure receipt persistence. If it is held, the step waits up to 30 minutes, then fails
  with `lock-busy` and no change. Rehearsal and drift are read-only for the live home and do
  not take the lock.
- **Remote-approval.** Installing Agent Ops is user-level and needs no root. If a later
  step does need root, it runs through `pkexec-queued`, and remote-approval routes the prompt
  to the owner's active seat. The tool announces the prompt in chat first and puts the
  instruction in the command, such as `pkexec /usr/bin/true APPROVE-agent-ops-install`.
- **Reboots.** No step reboots a machine. If a host needs a reboot to finish anything, the
  tool stops and the operator asks the owner right before rebooting, even if a plan already
  mentioned it.

## Migrating a legacy copy and a first install

**laptop-2** keeps its laptop-interface copy through the migration. Capture the
copy and exact PATH configuration, then switch effective resolution to host-providers.
Keep the copy while any recovery manifest references it. Consider removal only after
seven days of verified current state and separate owner approval for the exact deletion.

**server** needs a read-only inventory before it can be treated as a first
install. Check login and non-interactive PATH, expected launcher and provider locations,
legacy copies, plugin and hook registrations and user units. Record confirmed absence or
capture the discovered install. Inventory gaps block bootstrap. Verify the required CLIs
and shell path in rehearsal. Route any necessary profile change through the host's
configuration repo and include its live application in the approval scope.

**laptop** retains its existing snapshot and activation metadata as the
recovery target even without a bundle for that revision.

## What needs owner approval

The standing owner ruling in `narrow-owner-gate-and-new-modules.md`, recorded in
`b-20261214-2337-c7e8` and `b-20261215-0019-6c56`, reserves non-preapproved live installs,
external or production releases and non-carved deletes for the owner. The one-time
approval of this path is a design decision. This plan and its review grant no authority
to install, rehearse live, publish, roll back manually or delete.

File a per-release decision brief for an authenticated owner response. Bind consent to the
release ID, full SHA, bundle digest, ordered host identities, and explicit `--delivers` values.
Also bind the contract hashes, candidate and per-host rehearsal receipt IDs, recovery actions,
and pre-state profiles covered. A new artifact, scope, required evidence or recovery action
needs renewed consent. Before each live action and retry, resolve the owner decision and
current applicable holds under the target lock. Refuse on missing or stale evidence, changed
pre-state, or an unresolved hold. Consent to install cannot lift a separate hold. Require the
hold authority's explicit recorded clearance.

Automatic recovery is limited to the restoration steps authorized for that attempt. If
an applicable hold or missing authority blocks recovery, record the host as broken and
escalate. Manual rollback needs verified authority for the named host and restoration
target. An external release, root action, reboot, host expansion or non-carved cleanup
requires its own applicable authorization. Existing holds remain in force.

## Failure cases

| Failure | What the tool does |
| --- | --- |
| Commit not on `origin/master` | `build` refuses. |
| Rebuild digest differs | `build` fails; nothing is stored. |
| Host unreachable over SSH | Step fails with `unreachable`; walk stops; drift reports it. |
| Bundle digest mismatch after copy | Install refuses; bundle is deleted from the host's staging area. |
| Machine-upgrade lock busy for 30 minutes | Step fails with `lock-busy`; no change. |
| Rehearsal fails | Live install for that host is refused for this release. |
| Live verify fails | Restore verified pre-state under the lock; write `rolled-back` only after it matches; walk stops. |
| Rollback verify fails | Host marked `broken` in the ledger; a `blocker` brief goes to the division; no further automatic action. |
| Receipt cannot reach the ledger | Kept on the host; `status` retries; incomplete attempts keep the host ineligible. |
| Ledger and live answer disagree | Drift reports both values; dispatch skips the host. |
| A host needs a reboot | The tool stops; the operator asks the owner first. |

## Implementation units

Each numbered code unit is a build dispatch. Units 1 and 2 can run in parallel after the
charter grant. Units 3 through 7 follow in order. Unit 4 requires the verification plan's
candidate and live installer gates, including v7, in enforce mode. Unit 7 also requires
the verification plan's executable contracts and commit-to-unit linkage. Keep fleet
activation disabled while any dependency is missing.

| id | Unit | Work |
| --- | --- | --- |
| 1 | Installer inputs | Add `--bundle`, `--root` and version metadata to the copied install. |
| 2 | Bundle build | Build from a reachable commit, store the manifest, check reproducibility. |
| 3 | Receipts and ledger | Implement durable attempts, import and `release status`. |
| 4 | Rehearse, install, verify and rollback | Implement isolation, pre-state capture, locked activation and recovery, and both verification gates. |
| 5 | Drift | Wire nightly checks and selection eligibility, including rollout invalidation. |
| 6 | Approval briefs | Bind owner decisions to the attempt inputs and enforce live holds. |
| 7 | Fleet readiness | Implement per-host migration and bootstrap probes. The first fleet rollout is a separate owner-gated operations run after the code units pass. |

## Acceptance contract

Each build dispatch adds the named executable test and registers its unit and landed
commit in the verification plan's link ledger. A missing test or link cannot prove
delivery. These tests use disposable fixtures and do not make live changes.

```toml
[[unit]]
id = "1"
title = "Installer inputs"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_release_installer.py::test_copy_bundle_to_isolated_root"

[[unit]]
id = "2"
title = "Bundle build"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_release_fleet.py::test_reachable_commit_and_repeat_build"

[[unit]]
id = "3"
title = "Receipts and ledger"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_release_fleet.py::test_reconcile_pending_replayed_and_out_of_order_events"

[[unit]]
id = "4"
title = "Rehearse, install, verify and rollback"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_release_fleet.py::test_isolation_and_recovery_matrix"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_release_lifecycle.py::test_candidate_and_live_contract_gates"

[[unit]]
id = "5"
title = "Drift"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_release_drift.py::test_rollout_invalidates_dispatch_and_nightly_reports_drift"

[[unit]]
id = "6"
title = "Approval briefs"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_release_authority.py::test_refuse_changed_evidence_and_open_hold_on_retry"

[[unit]]
id = "7"
title = "Fleet readiness"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_release_fleet.py::test_inventory_and_order_for_four_host_profiles"
```

## Acceptance and verification

Before requesting live approval, collect fresh rehearsal receipts for the exact bundle on
all four hosts. For each rehearsal compare the live-boundary evidence, test failed
activation after a partial write, failed live verification, a held lock, and failed
recovery. Exercise bootstrap back to absence and legacy recovery back to the same links,
configs and units. Confirm a held lock changes nothing and failed recovery leaves the
host ineligible. Rehearsal expires after 24 hours or at the first change to the host
profile, boundary configuration, installer, contract or bundle. Under the target lock,
recheck freshness and the actual pre-state against the approved scope before mutation.
Refresh evidence and consent if stale.

After approval and hold clearance, run the separate four-host rollout. Require a matched
candidate/live receipt pair for every host and fresh `status`, `drift` and version
observations that agree on all four hosts. Check that a drifted host is refused for
dispatch. Publish the shared status pointer only after the fleet is verified. Fixture
acceptance proves implementation readiness. Fleet receipts prove the operational result.

## Sprawl scope

This adds one module, `agent_ops.release`, with a charter grant before unit 2 starts. The
expected surface is about six source files: manifest and bundle build, receipts and ledger,
the per-host steps, drift, the CLI, and approval briefs, plus their tests. It adds no
third-party dependency; `zstd` and `ssh` are already on all four machines and are invoked as
commands. `scripts/install.bash` grows by two options inside its existing module. Dispatch
host selection gains one read of the drift result, inside its existing module. Nothing in
this plan adds a service or a daemon; the nightly drift check rides the existing maintenance
timer.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation adds one module,
`agent_ops.release`, no service, one append-only JSONL ledger, and no new layer.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Design only; `agent_ops.release` is requested above. |
| New external services or daemons | 0 | 0 | 0 | Drift rides the existing maintenance timer; steps run as commands. |
| New protocols or wire formats | 0 | 0 | 0 | Receipts are JSON lines; transport is the existing SSH config. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | The module calls `scripts/install.bash`; it does not wrap it. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

not needed: bundles use `git archive` and `zstd`, digests reuse `tree_digest` and `hashlib`,
remote steps use the existing `ssh` config, and receipts use `json`. Fleet deployment tools
such as Ansible would add a third-party dependency and a second install layout, which this
plan exists to remove.

## Standing owner rules this plan follows

- Test every install in an isolated target first, then install on the real machine as a
  separate step.
- Ask the owner right before any reboot, even when a plan announced it.
- Copy explicit built artifacts; never link a live runtime path into a git working tree, and
  never use an editable install.
- Require owner consent for the exact live release and independently clear applicable holds.
