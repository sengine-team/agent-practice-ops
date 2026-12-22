---
kind: reference
status: active
created: 2026-12-06
last_verified: 2026-12-15
---

# Agent Ops diagrams

Architecture, stop-rule, and interaction-boundary diagrams for `agent-practice-ops`. Each `.puml` file is the editable source, and its rendered `.png` sits beside it. Validate sequence diagrams with `diagram-check` and render `.png` files with `plantuml -tpng docs/diagrams/*.puml` after the code they follow changes.

## Agent Index

- **Kind:** reference
- **Status:** active
- **Read when:** placing a new `agent_ops` file, checking which module may import which, tracing why a hook call paused or ended a run, or auditing producer -> state -> wake/delivery -> consumer boundaries for dead-ends and overlaps.
- **Search terms:** agent_ops modules, may_import, C4 component, stop rules, decide, pause, wrap-up, deadline, sequence diagram, interaction boundaries, garden-escalate, briefs, handoffs, inbox, wake_agent, decisions tick, clean, desk sleep, dead-end, overlap, shared stores, wake gaps.
- **Relates to:** [Decision record 0002](../adr/0002-split-agent-runs-into-seven-modules.md), [interaction-boundary wake and overlap gaps plan](../plans/2026-12-15-interaction-boundary-wake-gaps.md).

## The seven modules and their allowed imports

[modules.puml](modules.puml) is a C4 component picture of the plugin. It shows the seven `agent_ops` modules, the `agent-ops-hooks` entry files, and every import one module makes into another. The edges follow each module's `may_import` list in [agent-practice-sprawl.toml](../../agent-practice-sprawl.toml), and `agent-practice-sprawl check` reports the same edges. [Decision record 0002](../adr/0002-split-agent-runs-into-seven-modules.md) explains the split.

![The seven agent_ops modules](modules.png)

## How one hook event is judged

[stop-rules.puml](stop-rules.puml) is an activity picture of `decide` in `plugin/scripts/agent_ops/decide.py`. The hook calls `decide` once for each host event, such as a tool call or a turn end. `decide` answers allow, pause, wrap up or end. A pause lets the agent read but blocks its other tool calls until the owner resumes the run. Wrap up gives the agent 15 minutes to write its report.

The checks run in the order the picture shows:

1. An ended run always ends.
2. A paused run allows turn ends, reads, and writes to the run report, and pauses anything else. Past the deadline with the deadline rule enforced, this check is skipped. In the live hook a paused run never reaches `decide`, so it stays paused until the owner resumes or ends it.
3. An owner prompt is always allowed.
4. Past the deadline with the deadline rule enforced, the deadline rule alone decides: wrap up for the first 15 minutes, then end.
5. Otherwise every stop rule that fired is collected. Each rule is set to enforce or observe in the owner's settings. The strongest enforced action wins: end, then pause, then wrap up. A rule set to observe never changes the answer; the decision only names it.

![The stop rules for one hook event](stop-rules.png)

## Interaction boundaries, dead-ends, and overlaps (sequence diagrams)

Six sequence diagrams (sharing styling in [sequence-style.iuml](sequence-style.iuml)) render the shared stores (`briefs/<divname>.json`, `handoffs/<divname>.json`, and `handoffs/inbox/ & pointers/`) as explicit separate lifelines so every `producer -> state -> wake/delivery -> consumer` path, **dead-end** (red, `[GAP-01]`–`[GAP-14]`), and **overlap** (orange, `[OVLP-01]`–`[OVLP-10]`) is visually obvious. The Event x Channel matrix, Single-Writer Transition Ownership Table, exact `file:line` citations, and concrete fixes live in the companion [interaction-boundary audit and wake-up / overlap remediation plan](../plans/2026-12-15-interaction-boundary-wake-gaps.md).

### 1. Garden timers and `garden --escalate`

[seq-garden-escalate.puml](seq-garden-escalate.puml) traces `agent-garden-escalate.timer`, `agent-garden.timer`, and `agent-garden-refresh.timer` against `garden/*.md`, `briefs/`, `handoffs/`, and `handoffs/inbox/`. It highlights **GAP-01** (`garden --escalate` queues zero handoffs, never wakes `practice:ovr`, drops `eligible[1:]` at Level 3, and leaves `escalate-*.md` unread), **GAP-02** (`notify_oversee` ignores `wake=True`, and per-division digests never wake divisions), **GAP-03** (passive 30m refresh), and **OVLP-08** (all three garden timers run `garden_prune()` and `escalate_stale_messages()`).

![Garden timers and escalation sequence](seq-garden-escalate.png)

### 2. Brief producers: CLI wake path vs direct storage bypasses and dual-writes

[seq-briefs-to-desks.puml](seq-briefs-to-desks.puml) compares `agent-ops brief add` against direct `briefs.add_brief()` / `auto_brief_on_stop()` callers across explicit `briefs/`, `handoffs/`, and `handoffs/inbox/` lifelines. It highlights **GAP-04** (10+ internal producers bypass `desk_hook.wake()`), **GAP-05** (remote offload briefs relayed by `offload_return_collect` never wake the lead), **GAP-06** (`auto_brief_on_stop()` silent stop notices never wake the lead), **OVLP-01** (`dirty_report` dual-writes `handoffs/` and `briefs/`), and **OVLP-02** (`message oversee` dual-writes `inbox/oversee.json` and `briefs/oversee.json`).

![Brief producers and desk wake sequence](seq-briefs-to-desks.png)

### 3. Handoffs, durable inbox (`wake_agent`), tick delivery, and `agent-ops message`

[seq-handoffs-inbox-tick.puml](seq-handoffs-inbox-tick.puml) maps `agent-ops-tick.service`, `handoffs_deliver.py`, `wake.py`, `desk_handoffs.py`, `message_delivery.py`, `message_pointer.py`, and `message_stale.py`. It highlights **GAP-07** (six `wake_agent()` callers omitting `pointer=True` or writing to dead non-desk queues), **GAP-08** (`handoff deliver --skip-messages` skipping `deliver_held()`), **GAP-09** (`oversee_inbox_pointer` default `False` and Startup Snapshots omitting `handoffs/inbox/*.json`), **OVLP-05** (two-queue handoff/inbox mirroring requiring separate `ack` and `done`), **OVLP-07** (triple `check_stale(escalate=True)` escalation across `tick-schedule`, `clean`, and `garden`), and **OVLP-09** (split `agent:<name>` vs `<divname>` inbox queues).

![Handoffs, durable inbox, tick delivery, and message routing sequence](seq-handoffs-inbox-tick.png)

### 4. Decision routing (`decisions tick` <-> `oversee` <-> Owner)

[seq-decisions-oversee-owner.puml](seq-decisions-oversee-owner.puml) traces Herdr dialogs and decision-severity briefs across explicit `briefs/`, `decisions.json`, `handoffs/`, and `handoffs/inbox/` lifelines. It highlights **GAP-10** (decision briefs skip division review routing and suppress `_REVIEW_NOTE` while another question is active), **GAP-11** (`decisions tick` does not flush the `oversee` pointer directly), **GAP-12** (`0.75s` Herdr timeout drops observation, recovery, and notification), and **OVLP-03** (triple-channel lifecycle overlap and competing closers across `brief resolve`, `decisions close`, and `handoff done`).

![Decision routing across Herdr dialogs, briefs, oversee, and owner](seq-decisions-oversee-owner.png)

### 5. Workers, integration, clean/reap, and desk sleep/rotation

[seq-workers-clean-desks.puml](seq-workers-clean-desks.puml) traces dispatch admission (`dispatch_queue.py`), local and offload worker completion (`hook.py`, `stop_defer.py`, `offload_return_collect.py`, `dispatch_worktree_merge.py`, `pipeline.py`), pane/worktree reaping (`clean.py`, `clean_hold.py`, `clean_wait.py`, `dirty_report.py`), and standing desk lifecycle (`desk_sleep.py`, `rotate.py`, `scripts/install.bash`). It highlights **GAP-05**, **GAP-06**, **GAP-07**, **GAP-13**, **GAP-14**, **OVLP-01**, **OVLP-04** (conflict/defer double-wake hazard), **OVLP-06** (three competing timers and two sleep paths for standing desks), and **OVLP-10** (`pipeline` vs `tick-dispatches` merge race).

![Workers, integration, clean/reap, and desk sleep/rotation sequence](seq-workers-clean-desks.png)

### 6. Consolidated shared-store overlap map

[seq-overlaps-shared-stores.puml](seq-overlaps-shared-stores.puml) places `briefs/<divname>.json`, `handoffs/<divname>.json`, `handoffs/inbox/ & pointers/`, and `decisions.json / messages/*.json` side-by-side to display all ten verified duplicate-write, duplicate-trigger, and competing-consumer patterns (**OVLP-01** through **OVLP-10**) in a single view.

![Shared-store overlap map across briefs, handoffs, inbox, decisions, and messages](seq-overlaps-shared-stores.png)
