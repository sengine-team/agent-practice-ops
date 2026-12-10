---
kind: plan
status: draft
date: 2026-12-10
last_verified: 2026-12-10
level: I1
---

# Run selected Agent Ops workers on Legion

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-10
- **Read when:** adding Legion as a worker machine for Agent Ops dispatch or ticked runs.
- **Search terms:** Legion, remote workers, dispatch, tick, Herdr, SSH, brief relay.
- **Relates to:** [Remote workers feature request](../feature-requests/2026-12-03-agent-runs-remote-workers.md) and [standing divisions ADR](../adr/0004-general-staff-divisions-and-standing-oversee.md).
- **Evidence:** handoff `h-20261210-0322-98a5`, shared fact `legion-basement-worker-capacity-20261203`, and Agent Ops proof brief `b-20261210-0435-939e`.

## Goal

Keep divisions and scheduling on main. Legion runs selected light dispatches and ticked-run units. Main records each outcome and integrates any branch.

## Architecture

| Option | Benefit | Cost |
| --- | --- | --- |
| Main dispatches individual workers to Legion | Main keeps its queues and state. One division can use both machines and route individual jobs by their needs. | Remote startup, completion and failure handling need a common launch path. Code-writing jobs also need a Git handoff. |
| Move whole divisions to Legion's Herdr | A moved division can launch its workers near its leader using local Herdr. | Each division moves as a block. Existing checkouts, state, leader wakeups and integration depend on a reachable Legion or need a separate migration to preserve them. |

Choose individual workers. Make the first supported route explicit and give it one shared Legion slot. Keep existing callers on main by default. Leave GPU jobs, basement routing and automatic machine selection for later.

Use Legion's Herdr for interactive workers after checking that main can identify, prompt and stop a Legion pane through the existing link. Keep the one-workspace-per-project and one-tab-per-session rules. The SSH proof below checks a headless task and brief relay. Herdr lifecycle and Git delivery still require their own checks.

## Proof from main

The relay ran over SSH on `omarchy-legion-laptop` using the existing Claude Code 2.1.337 login and Haiku. It read Legion's online CPU count and asked the model for an operator brief. The remote shell confirmed its hostname, and the main process wrote the model's reply through the existing Agent Ops CLI.

Main listed the open brief `b-20261210-0435-939e` under division `agent-practice` and dispatch `d-20261210-0433-0955`. The model wrote, “This host exposes 20 online CPU threads available for operator workloads.”

To repeat the proof from main, pass the dispatch ID to the relay. Each successful invocation files one new brief. The script uses the existing SSH route, Claude login and main's Agent Ops install. It uses a temporary directory on Legion and requires no Legion-side installation.

```sh
sh scripts/legion-worker-poc.sh d-20261210-0433-0955
agent-ops brief list --division agent-practice --json
```

To undo the proof, stop invoking the script and resolve its brief. The finished run left no pane, unit, timer or service to stop.

```sh
agent-ops brief resolve b-20261210-0435-939e
```

## Tech Stack

Use the existing Python modules, Herdr link, SSH, Git and Agent Ops brief CLI. The scheduled path continues to use the existing main-side tick. Use the repository's pytest tests and `just ci` for verification.

## Global Constraints

- Keep claims, deadlines, integration, briefs and standing leaders on main. Give a remote worker a unit or dispatch identity, a prompt and a checkout path.
- Keep the proof CPU-only and user-level. Leave Legion's installed software, services and running divisions alone.
- Defer hash pinning and new gates until the owner has reviewed the proof.
- If Legion is unavailable before launch, report it and keep the work available on main. If a launch may already have succeeded, reconcile its remote identity or confirm exit before reissuing the job.

## Units

Each row owns one chartered module. The checks name existing test entry points for the follow-up work.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| legion-launch | Start and track a Legion worker | agent_ops.herdr_launch | | yes | `just test plugin/tests/test_herdr_launch.py` |
| legion-brief | Record remote results on main | agent_ops.divisions | | no | `just test plugin/tests/test_divisions.py` |
| legion-dispatch | Opt in to a Legion dispatch | agent_ops.dispatch | legion-launch, legion-brief | no | `just test plugin/tests/test_dispatch_release.py` |
| legion-placement | Record unit placement on main | agent_ops.units | | no | `just test plugin/tests/test_units.py plugin/tests/test_claims.py` |
| legion-tick | Launch and integrate remote units | agent_ops.workers | legion-launch, legion-dispatch, legion-placement | no | `just test plugin/tests/test_dispatch.py plugin/tests/test_spawn.py plugin/tests/test_integrate.py` |
| legion-cli | Wire ticked-run results to the brief store | agent_ops.cli | legion-brief, legion-tick | no | `just test plugin/tests/test_cli.py` |
| legion-drain | Stop and reconcile remote workers | agent_ops.fleet | legion-launch, legion-placement | no | `just test plugin/tests/test_fleet.py` |

### Start and track a Legion worker

- [ ] Extend `herdr_launch.py` to accept the target machine and return the machine with the pane and agent identifiers. Use the existing `l-legion` Herdr link. Keep startup, prompts and pane queries on the same machine.
- [ ] Before opening a pane, check the required checkout, Claude, and the user-level Agent Ops CLI. Probe SSH and Git access for branch work. If a job needs Legion-side hooks or a check command, verify those too. Missing tools keep the job on main. The capacity survey found neither `just` nor `agent-quota` on Legion's non-interactive SSH path.
- [ ] Keep one launch reservation on main across both dispatch paths. Reserve before opening a pane. Release after a confirmed failure or exit. Hold the slot when a disconnect leaves the result uncertain. Test simultaneous launches and a failed preflight with a fake Herdr runner.
- [ ] Stage the worker's result with `agent-ops brief add` in an attempt-specific temporary state directory on Legion. Use the attempt ID as the staged brief's run ID. Main pulls the result over SSH with `agent-ops brief list --json` against that directory. Main removes the temporary state after recording the outcome.

### Record remote results on main

- [ ] Extend `briefs.py` to store a brief once per attempt. The main-side dispatch or tick caller supplies the attempt identity after matching it to its launch record. Keep the existing atomic store.
- [ ] Test two deliveries for one attempt and independent delivery for a new attempt. Reuse the existing rendering so garden surfaces the result with the division's other briefs.

### Opt in to a Legion dispatch

- [ ] Add an explicit machine selector in `dispatch_worker.py` for brief-only investigation mode. Reuse verified startup and completion reporting. Keep dispatch builds, release jobs and interactive division tabs on main during this phase.
- [ ] Give the worker its attempt ID and temporary brief directory. Main reads the staged brief and files it after matching the attempt to the launch. Keep the normal main-side brief's dispatch ID.
- [ ] Check the default route and the unsupported remote modes in tests. Run one opt-in investigation dispatch from main and verify the resulting brief there.

### Record unit placement on main

- [ ] Extend `units.py` and `claims.py` to accept `main` or `legion` placement and record the actual machine on its claim. Default older records and plans to main. Add main-side claim and completion operations for a named remote attempt. Share the existing approval, lease and passing-check logic with local units.
- [ ] Test older plans, invalid placement, expired leases and completion for a replaced claim. The Legion worker's local state cannot authorize a claim or mark a unit done on main.

### Launch and integrate remote units

- [ ] Route tick and manual spawn through the same placement check. Before launch, main assigns the attempt and claims the unit. Main renews while the assigned pane is known to be active and releases on confirmed launch failure or exit. Keep the existing main-side cap and the shared Legion slot.
- [ ] Read the staged result through the shared launch path. Main accepts it from the assigned pane after the attempt finishes and only while that attempt still holds the claim. The remote worker cannot update main's records.
- [ ] Use the repository's `origin` for the pilot after confirming both clones reach the same remote with their existing Git credentials. Start Legion's isolated checkout at the assigned base. Push only the attempt ref `refs/heads/agent-ops/<run>/<unit>/<attempt>`.
- [ ] On main, read the commit with `git ls-remote` and fetch that exact attempt ref. Check that the fetched commit matches the advertised commit and descends from the assigned base. Run the approved unit check in the fetched worktree. On success, record completion and hand the commit to the existing `run/<id>/<unit>` merge path. Keep the normal scope and merge checks.
- [ ] Use fake Herdr and a local bare Git remote to test one successful integration. Cover replay, an old attempt, a missing ref, a ref changed during fetch, a wrong base, a failed check and merge conflict. Then run one disposable light unit before unattended use.

### Stop and reconcile remote workers

- [ ] Extend `fleet.py` to read the machine from the claim, use it when draining a worker and report unconfirmed exits. Keep a disconnected remote attempt visible until its exit is confirmed.
- [ ] Test unreachable Legion, late completion and normal drain. Run the drain check against a disposable unit before a live rollout.

### Wire ticked-run results to the brief store

- [ ] Pass the existing main-side brief writer into tick from the CLI. Tick owns the attempt check and completion order. The CLI joins the worker and brief APIs without adding a dependency between their modules.
- [ ] Test the ordinary `agent-ops tick` entry point. Replaying the same completion must neither merge again nor add another brief.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Extend the seven chartered modules above. |
| New external services or daemons | 0 | 0 | 0 | Use SSH, the existing Herdr link and main's scheduler. |
| New protocols or wire formats | 0 | 0 | 0 | Reuse brief JSON and Git refs over existing transports. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Extend existing launch and integration paths. The standalone relay is only for the proof. |
| New lines, estimated | 700 | 700 | 0 | Launch 120, briefs 50, dispatch 55, placement 120, workers 255, CLI 50 and fleet 50, including tests. |

Sprawl is in enforce mode with a tracked baseline. Measure each module before starting its follow-up unit. Fit the unit within its existing ceiling or bring a specific budget change back for review.

## Library search

not needed: the proof and the follow-up reuse the installed tools, the existing subprocess runner and the current brief, claim and Git stores.

## Roll back the pilot

Stop selecting Legion for dispatch and remove Legion placement from future runs. Drain any active remote worker and confirm exit before freeing its slot. Preserve the main-side records so any unmerged branch or incomplete unit can be reconciled.

## Git workspace pilot from main

The pilot sends an explicit base commit to Legion and returns the worker's branch and report over SSH. Git bundles carry the commits directly between the two machines. Main keeps scheduling, claims, checks, and integration. The pilot is a manual command for selected light jobs using GPT-6.2-Sol.

From the source repository on main, set `pilot` to the absolute path to `scripts/legion-workspace.bash`. Assign a unique `run/unit/attempt` ID to `attempt` and supply the full SHA-1 commit ID in `base`. Set `prompt_file` to a file with the requested changes and checks. Ask the worker to commit on its assigned branch and report the result.

```bash
"$pilot" prepare "$attempt" "$base"
"$pilot" run "$attempt" "$base" < "$prompt_file"
"$pilot" status "$attempt" "$base"
"$pilot" collect "$attempt" "$base" > worker-report.txt
```

Legion creates a private checkout under `~/.local/state/agent-ops/legion-git/<run>/<unit>/<attempt>/checkout` with no Git remote. Main and Legion use the same attempt branch, `refs/heads/agent-ops/<run>/<unit>/<attempt>`. Collection checks the branch, base ancestry, and report's commit before creating the local ref. A repeat collection accepts the same commit. Main leaves its checked-out branch in place and can run its usual checks against the returned ref.

After a disconnect, run `status` with the same attempt ID. A busy response means a command still holds the Legion lock. A complete attempt is ready to collect. An incomplete attempt can retry if its checkout is clean and still at the assigned base.

If the attempt has uncommitted changes or a commit without a completion record, inspect it on Legion before starting a fresh attempt. The `status` command prints the checkout path. Look for `worker.log` next to the `checkout` directory. Preparing an existing attempt leaves its files in place. The pilot keeps all attempt directories for recovery.

The disposable checklist proof returned commit `de77bd4c7033efd69e441f36c97900315dc73b6c` and the worker's report to main from base `a7875770b67fd2cfec516fb6b8d0e42030921128`. Main independently ran `git diff --check` and verified the one-line edit. An earlier attempt retained its uncommitted edit after Codex denied a write to Git metadata. The successful retry used a fresh attempt and gave Codex write access to that checkout's `.git` directory.
