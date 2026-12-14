---
kind: plan
status: draft
date: 2026-12-14
last_verified: 2026-12-14
level: I1
---

# Garden comms detectors, desk inbox pointers, interactive sweep and chat phases 2 and 3

Teach garden to report comms failures, Herdr pane drops and provider drift, add a 2-hour agent-practice escalation pass, fix the desk inbox pointer lookup and the interactive tab sweep, and finish `agent-ops chat` phases 2 and 3.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-14
- **Read when:** carrying out owner order h-20261214-0939-bd9b or the audit in brief b-20261214-0944-d885, changing garden detectors, inbox pointers, the interactive tab sweep or `agent-ops chat`, or granting this plan's Sprawl raises.
- **Search terms:** garden detectors, comms failures, inbox pointer, no Herdr agent matched, ack failure, agent_session, provider parity, skill size drift, worktree conflict noise, escalation pass, guardrail pass, outcome metrics, revert rate, spawn wait event, cleanup refusal reasons, chat from-brief, chat layout pin.
- **Relates to:** [chat workspace plan](2026-12-13-chat-workspace.md), [standing handoffs](../features/standing-handoffs.md), [deterministic cleanup](../features/deterministic-cleanup.md) and [installer smoke](../features/installer-smoke.md).

## Goal

Owner order h-20261214-0939-bd9b, given 2026-12-14 at 04:39 EST, has three parts. This plan covers parts 1 and 2. Part 3, the research audit, is a separate read-only worker.

1. Garden misses the failures the owner keeps finding by hand. It should report comms failures, live Herdr pane drops, provider parity and skill-size drift, collapse stale worktree conflict noise, and run an automatic 2-hour pass that escalates what persists to agent-practice.
2. Four gaps need fixing: the desk inbox pointer lookup, the oversee skill size check, exited tracked tabs in the interactive sweep, and chat phases 2 and 3.

The read-only audit for part 3 reported in brief b-20261214-0944-d885. practice:ovr asked to fold seven of its findings into this plan:

- Item 1: a scheduled guardrail pass.
- Item 3: less noise in `garden/latest.md`.
- Item 4: a separate event for the benign spawn wait.
- Item 5: cleanup refusal reasons.
- Item 8: revert rate and responsiveness beside token volume.
- Doc fixes A, B and C.

Items 2 and 6 stay out. Item 2, dead-tmp cleanup, is handled with the follow-ups of dispatch d-20261214-0921-e8bf. Item 6, authority enforce mode, is owner tier. Item 7, flagging modules whose budgets keep being raised, was not in the list to fold, so this plan leaves it out too.

This document is the plan only. No product code is in this change.

## Architecture

All new detectors live in `agent_ops.garden`, which may already import `agent_ops.wake`, `agent_ops.divisions` and the subprocess runner they need. So no detector adds an import edge. The escalation pass is a new `--escalate DIVISION` flag on `agent-ops garden`. It runs after the normal sweep, compares this pass's system findings with the last pass and files deduplicated briefs. A new systemd user timer runs it every 2 hours from the installed snapshot. At level 3, a guardrail pass starts one build worker to add a check for the finding, so repeated failures turn into checks rather than prose. A new outcomes section puts revert rate and responsiveness beside the token tables. The pointer fix stays in `agent_ops.message`, the spawn wait event in `agent_ops.workers`, the refusal reasons in `agent_ops.cleanup`, the token table trim in `agent_ops.token_usage`, the sweep fix in `agent_ops.interactive`, the conflict window in `agent_ops.dispatch_worktree`, and the chat work in `agent_ops.chat` and `agent_ops.oversee`.

## Tech Stack

Python with the existing pytest harness and fake Herdr runners, Bash for the installer and its smoke test, and systemd user units. Agent Practice Sprawl budgets apply.

## Global Constraints

- Build each piece as a working proof of concept first, with no new gates.
- Never enable or start a new timer on the live machine in this run. Prove the timer in `tests/install-smoke.bash` only. Installing it live is a separate step after the owner sees the result.
- Systemd units link to the copied, immutable snapshot under `~/.local/share/agent-practices/host-providers/agent-practice-ops/<commit>`, never to a working tree. No hot reload.
- Never move, relabel or close a pane, tab or workspace that the code under change did not create, except the interactive sweep's existing close rule.
- Keep `plugin/skills/oversee/SKILL.md` at or under 24,000 bytes.

## What the evidence shows today

These were measured on omarchy-main on 2026-12-14 between 04:40 and 05:00 EST, at master commit 85e4871.

### Desk inbox pointers never reach their desk

The desk tick holds every owed division pointer with "no Herdr agent matched". The journal for `agent-ops-tick.service` at 04:41:49 shows `Pane notified: 0 pointer(s).` and five held pointers:

| Pointer mark | Mark text | Desk agent |
| --- | --- | --- |
| `agent:local-generation-services.pointer` | `local-generation-services` | `ovr-local-gen` |
| `agent:omarchy.pointer` | `omarchy` | `ovr-omarchy` |
| `agent:pdomain.pointer` | `pdomain` | `ovr-pdomain` |
| `agent:retvrn-to-civ.pointer` | `retvrn-to-civ` | `ovr-globe-civ` |
| `agent:series-engine.pointer` | `series-engine` | `ovr-series-eng` |

The cause is in two places:

- `wake.wake_agent` writes the raw message target into the mark.
- `message_delivery.flush_pointers` resolves that text with `message_idle.resolve_herdr_target`. That goes through `divisions.agent_target_name`, which maps only a `<short>:ovr` or `ovr:<short>` label to the desk name. A bare division name such as `omarchy` passes through unchanged and matches no Herdr agent.

Commit f5529e7 fixed the same mismatch for acknowledgments. `handoff_identity.is_live_leader` now resolves `agent:<target>` through `divisions.find_desk`. It still passes `agent_only=True` for targets that are not desk labels, so an `agent:omarchy` queue only matches an agent literally named `omarchy`. The pointer fix and the ack check should use one rule.

### Garden has no comms, pane-drop or provider detectors

`garden._host_findings` reports blocked Herdr agents, failed systemd units, event counts, ledger incidents, unfinished interactive handoffs, worktree conflicts and the nightly review. None of the failures above appears in `garden/latest.md`. Nothing reports:

- Owed pointers, unread inbox notices, or a rejected `agent-ops handoff ack`. `handoffs_cli._receivable` prints "Only the receiving agent can acknowledge this handoff." and logs nothing.
- Missing `agent_session` on agy panes. `herdr pane list` shows it on all 38 Claude, 14 Codex and 3 Grok panes, and on none of the 25 agy panes.
- Desk or chat tabs left without a live agent.
- Host providers installed at different Agent Ops revisions, or a shipped skill nearing the 24,000-byte limit.

### Worktree conflict noise fills the digest

`dispatch-worktrees.json` holds 2,023 records: 1,350 merged, 587 active and 86 conflict. By dispatch date, the conflict records are 8 from December 9, 21 from December 10, 35 from December 11, 13 from December 12, 7 from December 13 and 2 from December 14. `dispatch_worktree.scan_conflicts` emits one finding for each, with no age limit. The latest digest's system findings end with "... 419 additional finding(s) omitted".

Commit ec768dc, "Close completed dispatch worktree records", is not on master. Master has fc246e1, which has the same title but a smaller change and no reconcile module. The conflict window below does not need either commit to work. Once ec768dc or its successor lands and closes the stale active and conflict records, what remains collapses further.

### The oversee skill size check already exists

`plugin/tests/test_skill_size.py`, added in commit 71be3cc, fails `just ci` when any `plugin/skills/*/SKILL.md` exceeds 24,000 bytes. That is exactly the tree `install.bash` copies into the agy bundle before `agy plugin validate --strict`. `plugin/skills/oversee/SKILL.md` is 23,343 bytes, leaving 657 bytes of headroom. This plan adds no new check. The garden skill-size detector in unit `garden-detectors` covers a bundle installed from a commit that skipped CI.

### The interactive sweep keeps exited tabs whose agent is gone

`interactive_sweep._sweep_one` closes a tracked tab only when the pane's `agent_status` is `exited` or `stopped`. If Herdr leaves a pane with no agent, or with status `unknown`, after its agent exits, the sweep keeps that tab forever. The unit's first test should confirm which shape Herdr reports. `interactive_store.is_protected_pane` also keeps any tab whose live label is no longer an interactive label. That is right for a tab someone reused, but the record is never pruned. One session is tracked today: `sys:ovr-int-machine-configuration-common` on `wTX:p9`. Its agent is still idle, and its cwd is a deleted worktree.

### Chat phase 1 is on master

`agent_ops.chat` handles `chat SUBJECT` and `chat list` in investigate and review modes. `layout._AUTO_AFTER` already includes `chat`, so the auto layout pass runs after it. Three items are left: `--from-brief`, build mode with one repo, and pinning `chat` in the sidebar. The owner's order also asks that the owner's chat stay apart from cron ticks and division leads.

### What the audit found, rechecked here

The audit's line references were rechecked at master commit 85e4871. Where the live state has moved since, the numbers here come from the recheck.

- **Item 1: no scheduled guardrail work.** `agent-garden.service` and `agent-garden-refresh.service` run only `agent-ops garden`, which writes a digest. The garden-guardrails skill runs only when someone starts it by hand.
- **Item 3: the token table dominates the digest.** `garden/latest.md` is 1,140 lines. Its "By run/dispatch" table, rendered by `token_usage_render.render_markdown_section`, runs from line 447 to line 1110, which is 663 lines. The conflict window is the `conflict-window` unit above.
- **Item 4: the benign spawn wait counts as a failure.**
  - `spawn.py:490-495` raises `SpawnError` when a worker spawned for the unit has not claimed it yet.
  - `dispatch_batch.py:117` logs every `SpawnError` as `tick-spawn-failed`.
  - `garden_scan._ALERT_KINDS` counts that kind as an alert.

  The event log now holds 233 `tick-spawn-failed` events. Of these, 115 are that wait, 115 are `herdr agent start failed` and 3 are Codex hook listing errors. The audit counted 185 waits in the last 300, before the log was pruned.
- **Item 5: refusals print as a bare count.** `cleanup.append_markdown`, at `cleanup.py:144-145`, prints only `CleanupResult.summary_line()`, such as "183 refused". Each refusal is already stored as `<ident>: <reason>`, such as `active`, `dirty`, `locked` or `remove failed`, so the reasons are available.
- **Item 8: the digest reports volume only.** Garden reports tokens and cache hits, and nothing about reverts or how fast briefs and handoffs get handled.
- **Doc fix A: the chat docs lag the code.**
  - `docs/plans/2026-12-13-chat-workspace.md` still says `status: draft` and "no product code", and its lines 47, 120 and Q3 say chats take focus only with `--focus`. `chat_cli.py` focuses by default and offers `--no-focus`.
  - `docs/features/` has no chat page.
  - `plugin/skills/oversee/SKILL.md:81` still sends owner collaboration to `int:` tabs on `<short>:ovr`.
- **Doc fix B: a stale workflow count.** `docs/features/README.md` says "twenty-four workflows", but its table has 28 rows.
- **Doc fix C: the cleanup timer page differs from the live timer.** `deterministic-cleanup.md` step 5 describes the shipped unit, which runs `agent-ops clean --apply --keep-done`. On omarchy-main, a local drop-in in `~/.config/systemd/user/agent-ops-cleanup.service.d/` replaces it with `clean --apply --host-sessions` followed by `clean-scratch --apply`.

## Module sizes and the raises this plan needs

Sizes come from `agent-practice-sprawl measure --json` at commit 85e4871. Each unit's growth is an estimate of source and test lines. The new budget rounds the estimate up and adds a little headroom.

| Module | Current / budget | Unit | Estimated growth | New budget |
| --- | --- | --- | --- | --- |
| `agent_ops.garden` | 523 / 530 | `garden-detectors`, `garden-escalation`, `guardrail-pass`, `outcome-metrics` | about 150, 75, 50 and 70 source lines | 880 |
| `tests.garden` | 261 / 261 | `garden-detectors`, `garden-escalation`, `guardrail-pass`, `outcome-metrics` | about 170, 90, 60 and 70 test lines | 660 |
| `agent_ops.message` | 1512 / 1512 | `desk-pointer` | about 10 | 1525 |
| `tests.message-pointer` | 246 / 246 | `desk-pointer` | about 30 | 280 |
| `agent_ops.handoffs` | 774 / 774 | `desk-pointer` | about 6 | 785 |
| `tests.handoffs` | 610 / 610 | `desk-pointer` | about 25 | 640 |
| `agent_ops.interactive` | 550 / 550 | `sweep-exited-tabs` | about 12 source and 30 test | 595 |
| `agent_ops.dispatch_worktree` | 779 / 780 | `conflict-window` | about 14 | 795 |
| `tests.dispatch_worktree` | 577 / 577 | `conflict-window` | about 30 | 610 |
| `agent_ops.chat` | 413 / 420 | `chat-from-brief` | about 30 source and 70 test | 520 |
| `agent_ops.oversee` | 1102 / 1102 | `chat-layout-pin` | about 4 | 1110 |
| `tests.relabel` | 578 / 579 | `chat-layout-pin` | about 15 | 595 |
| `agent_ops.workers` | 1271 / 1271 | `spawn-wait-event` | about 6 | 1280 |
| `tests.spawn` | 943 / 945 | `spawn-wait-event` | about 20 | 965 |
| `tests.cleanup` | 379 / 379 | `cleanup-reasons` | about 20 | 400 |
| `agent_ops.cleanup` | 1301 / 1357 | `cleanup-reasons` | about 10 | fits, no raise |
| `agent_ops.token_usage` | 1859 / 1950 | `token-table-trim` | about 8 | fits, no raise |
| `tests.token_usage` | 431 / 496 | `token-table-trim` | about 15 | fits, no raise |

No unit adds a module, a third-party dependency or an import edge. Every raise is a `limit-weakening` grant on an existing module, which practice:ovr may grant with an independent expert opinion under b-20261213-2136-2d1b. The new files join existing modules:

- `plugin/scripts/agent_ops/garden_comms.py` and `plugin/scripts/agent_ops/garden_providers.py` join `agent_ops.garden`.
- `plugin/scripts/agent_ops/garden_escalate.py`, `garden_guardrails.py` and `garden_outcomes.py` join `agent_ops.garden`.
- `plugin/tests/test_garden_escalate.py`, `test_garden_guardrails.py` and `test_garden_outcomes.py` join `tests.garden`.

`agent_ops.garden` grows from 523 to about 868 lines, about 66%. That is the largest cost in this plan. The new code stays within the module's charter, which is auditing state into digests, and it adds no import edge. `garden_outcomes.py` reads handoff JSON rows through `divisions.read_json_list`, as `garden_prune_handoffs.py` does, rather than importing `agent_ops.handoffs`. The alternative is a new `agent_ops.garden_signals` module holding the detectors, escalation, guardrail pass and outcomes. Only the owner can approve a new module, so this plan takes the raise. If the lead would rather split, the four garden units keep their files apart, so a later structural split can move them unchanged.

Docs, Bash files under `scripts/` and `tests/`, the systemd units and `SKILL.md` are outside Sprawl's `source` globs, so they need no budget.

## Units

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| conflict-window | Collapse worktree conflict findings older than 72 hours into one line | agent_ops.dispatch_worktree, tests.dispatch_worktree | - | yes | `just test plugin/tests/test_dispatch_worktree.py plugin/tests/test_garden.py` |
| garden-detectors | Report comms failures, Herdr pane drops, provider parity and skill-size drift | agent_ops.garden, tests.garden, unassigned | - | no | `just test plugin/tests/test_garden.py plugin/tests/test_skill_size.py` |
| garden-escalation | Add the 2-hour agent-practice escalation pass and its timer | agent_ops.garden, tests.garden, unassigned | - | no | `just test plugin/tests/test_garden_escalate.py` |
| desk-pointer | Resolve inbox pointers and acks to the ovr-short desk and log refused acks | agent_ops.message, tests.message-pointer, agent_ops.handoffs, tests.handoffs | - | no | `just test plugin/tests/test_message_pointer.py plugin/tests/test_handoffs.py` |
| sweep-exited-tabs | Close tracked interactive tabs whose agent is gone and prune reused ones | agent_ops.interactive | - | no | `just test plugin/tests/test_interactive.py plugin/tests/test_chat.py` |
| chat-from-brief | Add chat --from-brief, build mode with one repo, and owner chat isolation | agent_ops.chat, unassigned | - | no | `just test plugin/tests/test_chat.py plugin/tests/test_skill_size.py` |
| chat-layout-pin | Pin the chat workspace first among interactive workspaces | agent_ops.oversee, tests.relabel | - | no | `just test plugin/tests/test_layout_auto.py` |
| guardrail-pass | Start one guardrail build worker for a finding that reaches level 3 | agent_ops.garden, tests.garden, unassigned | garden-escalation | no | `just test plugin/tests/test_garden_guardrails.py plugin/tests/test_garden_escalate.py` |
| outcome-metrics | Report revert rate and responsiveness beside token volume | agent_ops.garden, tests.garden, unassigned | garden-detectors | no | `just test plugin/tests/test_garden_outcomes.py plugin/tests/test_garden.py` |
| token-table-trim | Cap the per-dispatch token table in garden digests | agent_ops.token_usage, tests.token_usage | - | no | `just test plugin/tests/test_token_usage.py` |
| spawn-wait-event | Log the not-claimed-yet spawn wait as tick-spawn-pending | agent_ops.workers, tests.spawn | - | no | `just test plugin/tests/test_spawn.py` |
| cleanup-reasons | Print cleanup refusal reasons in the garden digest | agent_ops.cleanup, tests.cleanup | - | no | `just test plugin/tests/test_cleanup.py` |
| docs-fixes | Fix the chat, feature index and cleanup timer docs | unassigned | chat-from-brief | no | `just docs` |

## Integrator paths

- `agent-practice-sprawl.toml`

## Integrator config writes

- `agent-practice-sprawl.toml`

## How the units run together

Ten of the thirteen units are independent and can run at once. Three wait for one other unit each:

- `guardrail-pass` waits for `garden-escalation`, because it edits `garden_escalate.py`.
- `outcome-metrics` waits for `garden-detectors`, because it edits `garden.py`.
- `docs-fixes` waits for `chat-from-brief`, because the chat page documents what that unit ships. Each unit check runs only its own tests, so a unit passes before the Sprawl raises land.

The integrator owns `agent-practice-sprawl.toml`. Right after `units init`, and before the first tick spawns workers, it commits the granted raises and new paths to the integration branch. Each raise carries its grant's brief ID in a comment, in the style of the existing comments. The new paths are:

- `plugin/scripts/agent_ops/garden_comms.py`, `garden_providers.py`, `garden_escalate.py`, `garden_guardrails.py` and `garden_outcomes.py`, added to `agent_ops.garden`.
- `plugin/tests/test_garden_escalate.py`, `test_garden_guardrails.py` and `test_garden_outcomes.py`, added to `tests.garden`.

Sprawl accepts a module path that does not exist yet, with a warning. This was checked on this branch: adding two such paths left the failure count unchanged. The four garden units also list `unassigned`, so they can write their new files even if a worker starts before that commit. After all units merge, the integrator runs `just ci` once on the integration branch.

## Work and acceptance checks by unit

No two units that run at the same time write the same file. The four garden units share a module. Only the pairs joined by `depends_on` share a file, and they run one after the other. No unit writes `agent-practice-sprawl.toml`.

### garden-detectors

Own `garden.py`, `garden_scan.py`, `garden_host.py`, the new `garden_comms.py` and `garden_providers.py`, and `plugin/tests/test_garden.py`. Wire each detector into `garden._host_findings`. Each finding starts with a fixed prefix, so `garden-escalation` can key on it without importing these files.

- **`comms:` findings, in `garden_comms.py`:**
  - A pointer mark older than 30 minutes, with its queue, its target and whether `divisions.find_desk` resolves the target or the queue to a desk.
  - Inbox notices unacknowledged for over 2 hours, counted by queue.
  - A queue named `agent:<x>` whose `<x>` resolves to a configured division, which shows a split inbox.
- **Refused acks.** Add `handoff-ack-refused` to `garden_scan._ALERT_KINDS`, so the events that unit `desk-pointer` logs are counted. Leave `tick-spawn-pending`, from unit `spawn-wait-event`, out of that set.
- **`herdr:` pane drops, in `garden_host.py`.** Read `herdr pane list` and `herdr workspace list` once each.
  - A tab in `oversee`, a `<short>:ovr` workspace or `chat` whose pane has no agent, or whose agent status is `unknown`.
  - A count of agy panes with no `agent_session`, as one line.
- **`providers:` and `skills:`, in `garden_providers.py`:**
  - Compare the Agent Ops revision each host has installed with the revision of the `agent-ops` command link. Read the Claude marketplace path from `claude plugin marketplace list --json`, the Grok and agy entries from `grok plugin list --json` and `agy plugin list --json`, and the Codex marketplace name from `codex plugin marketplace list --json`. Report a host that differs or cannot be read, not a host that is absent.
  - Report any `SKILL.md` in the installed snapshot over 95% of 24,000 bytes, which is 22,800 bytes. Today that reports `oversee` at 23,343 bytes. The lead may lower the threshold if the line proves to be noise.

All Herdr and host CLI calls go through the existing `ExecFn`, so tests use fake runners. Cover each finding, its absence, and an unreadable CLI answer, which yields no finding and no crash.

### garden-escalation

Own `garden_cli.py`, the new `garden_escalate.py`, `plugin/tests/test_garden_escalate.py`, two new units `plugin/systemd/agent-garden-escalate.service` and `plugin/systemd/agent-garden-escalate.timer`, `scripts/install.bash` and `tests/install-smoke.bash`.

The command is `agent-ops garden --since 2h --escalate DIVISION`. It runs the normal unscoped sweep, so the host detectors run, and it writes `garden/escalate-<division>.md` instead of `latest.md`. Then it compares the system findings with `garden/escalation-<division>.json`. Each finding's key is its text with counts such as `x21` removed. A finding climbs one level each time it appears in consecutive passes:

1. **First pass:** it is in the digest only.
2. **Second consecutive pass:** about 2 hours later, it goes into one `info` brief to DIVISION that lists every finding newly at this level. The brief is deduplicated with `briefs.find_info_brief` and keyed by the pass.
3. **Third consecutive pass:** a `decision` brief asks the lead to choose a guardrail under the garden-guardrails skill, layer 1 to 3. There is one brief per finding key, and it is never refiled while open. Unit `guardrail-pass` later replaces this brief with a guardrail worker. Put the level 3 action in one function, so that unit changes one call.

A finding that misses a pass drops back to the first level. Escalation reads only system findings, never division briefs, so it cannot echo its own briefs.

The timer runs the service 20 minutes after startup and then every 2 hours. The service runs `%h/.local/bin/agent-ops garden --since 2h --escalate agent-practice`. Add a `--garden-escalate-timer` installer flag, modeled on `--cleanup-timer`. It links both units into the snapshot without enabling them, and `--uninstall` removes them. `refresh_systemd` already relinks existing links to each new snapshot.

Test the level climb, the drop back, dedupe across reruns, and a dry run that files nothing. Extend `tests/install-smoke.bash` to link, refresh and unlink the new units in its scratch home.

### desk-pointer

Own `message_delivery.py`, `handoff_identity.py`, `handoffs_cli.py`, `plugin/tests/test_message_pointer.py` and `plugin/tests/test_handoffs.py`.

In `flush_pointers`, resolve each owed queue to its desk before the Herdr lookup. Try `divisions.find_desk(target)` first, then `find_desk(queue.removeprefix("agent:"))`, and use `divisions.agent_name(div)`, which gives `ovr-<short>`. When neither matches, keep today's raw lookup. In `is_live_leader`, let an `agent:<x>` queue match a division by name as well as by desk agent name, so a desk can acknowledge what its pointer told it to read. When `_receivable` refuses an ack, log a `handoff-ack-refused` event with the handoff ID and queue.

Replay the five marks from the evidence table. Each must resolve to its `ovr-<short>` desk and type once when the desk is idle and empty. Test that an ack from that desk on an `agent:<division>` queue succeeds and that one from another desk is refused and logged. Keep f5529e7's tests green.

### sweep-exited-tabs

Own `interactive_sweep.py`, `interactive_store.py` and `plugin/tests/test_interactive.py`.

Treat a tracked pane as exited when it has no agent, or its status is `unknown`, and no live agent row names its pane. Close it only if it still carries the recorded interactive label and is not focused. If the live label is no longer interactive, drop the record and leave the pane alone, because someone reused the tab. Never close a desk agent: keep the `oversee` and `ovr-` guard.

Test five cases:

- A pane with no agent and an interactive label is closed.
- A pane with status `unknown` and no live row is closed.
- A focused one is kept.
- A relabelled pane is pruned from the records but not closed.
- A live chat tab is kept.

`test_chat.py` must stay green, because chat tabs use the same sweep.

### conflict-window

Own `dispatch_worktree.py` and `plugin/tests/test_dispatch_worktree.py`. This is also audit item 3's window fix, at `dispatch_worktree.py:147-158`.

Give `scan_conflicts` a keyword-only `now` that defaults to the current time, so `garden.py` needs no change. Conflict records created within the last 72 hours keep one line each. Older ones collapse into one line:

`dispatch-worktree: N conflict record(s) older than 3d in M repo(s), oldest <dispatch id>; see agent-ops cleanup`

Test the cutoff boundary, the summary line, and an empty result. Do not change or delete any record. Closing stale records belongs to ec768dc or its successor.

### chat-from-brief

Own `chat.py`, `chat_cli.py`, `plugin/tests/test_chat.py` and `plugin/skills/oversee/SKILL.md`. This is phase 2 of the [chat workspace plan](2026-12-13-chat-workspace.md).

- **`--from-brief BRIEF`.** Find the brief with `briefs.list_briefs`. Use its title as the subject when none is given, its summary as the task text, and its division as the binding. Refuse an unknown ID and launch nothing.
- **`--mode build`.** Allow it with exactly one repo, and keep refusing it with none or several.
- **The owner's chat stays apart from cron ticks and division leads.** Unbound chats already launch with division `oversee`, but under an `ao-` agent name in the `chat` workspace. Add tests that a chat agent never receives:
  - `wake_agent("oversee")`.
  - The Oversee inbox pointer.
  - A garden `notify_oversee`.
  - A desk wake.
  - Anything from `agent-ops tick` or `tick-dispatches`.

  Each of these must resolve only the `oversee` agent in the `oversee` workspace, or the `ovr-<short>` desk. If a test finds a path that does reach a chat, fix it in the chat module, or file a decision brief naming the module that has to change.
- **The skill lines, which include audit doc fix A.** In the oversee skill, rewrite the line at `SKILL.md:81` so owner collaboration goes to `agent-ops chat <subject>` rather than an `int:` tab on `<short>:ovr`. Keep `--interactive` only for build work that must run in a division's repo. Add the phase 2 line: when the owner starts a conversation unrelated to the queue, offer `agent-ops chat <subject>` or `--from-brief`. The file has 657 bytes of headroom, so make the rewrite shorter than the line it replaces. It must stay at or under 24,000 bytes, and `test_skill_size.py` checks it.

### chat-layout-pin

Own `layout_order.py` and `plugin/tests/test_layout_auto.py`. This is phase 3 of the chat workspace plan, and the owner's order settles its question Q2 in favor of a pin. In `compute_order`, place `chat` first in the interactive block, ahead of other unmanaged workspaces, keeping the rest in their relative order. Test that it lands between `oversee:ao` and the first `<short>:ovr`, and that other unmanaged workspaces keep their order. The auto pass already runs after `chat`, through `_AUTO_AFTER`.

### guardrail-pass

This is audit item 1. Own the new `garden_guardrails.py` and `plugin/tests/test_garden_guardrails.py`. Change only the level 3 call in `garden_escalate.py`.

At level 3, instead of the decision brief, start one build worker with `agent-ops dispatch <repo> "<task>" --mode build --division <division>`. Run it through the garden `ExecFn`, so no import edge is added. `<repo>` is the division's own repo from its configuration, which for agent-practice is `agent-practice-ops`.

The task text names the finding, its first-seen time and its pass count. It tells the worker to follow the garden-guardrails skill and add the lowest layer check that would have caught the finding. The worker files its own gate brief, so deterministic integration and the lead's review work as for any build dispatch.

Limits:

- At most one dispatch per pass.
- At most one dispatch per finding key in 7 days, recorded in `escalation-<division>.json`.
- The dispatch queue's admission rules still apply.
- If the dispatch command fails, file the old `decision` brief instead.

After a dispatch, file one `info` brief that names the finding and the dispatch ID.

Test five cases with a fake `ExecFn`:

- One dispatch at level 3.
- No second dispatch in 7 days.
- One dispatch per pass when several findings reach level 3.
- The fallback brief when the dispatch fails.
- No dispatch on a dry run.

### outcome-metrics

This is audit item 8. Own the new `garden_outcomes.py`, `plugin/tests/test_garden_outcomes.py` and the one call in `garden.py` that appends the section.

Add a short `## Outcomes` section after the token section, at most one line per repo and one per division.

- **Revert rate per repo:** commits in the window whose subject starts with `Revert "`, over all non-merge commits on the repo's default branch. Read them with `git log --since` through the existing runner, for `garden.default_repos`.
- **Responsiveness per division:** the median and 90th percentile of three times, over records that finished in the window.
  - Brief created to resolved, for `decision` and `blocker` briefs.
  - Handoff created to delivered.
  - Handoff delivered to done.

  Read handoff rows with `divisions.read_json_list`, as `garden_prune_handoffs.py` does.

Test empty data, a single record and the percentiles. Test a revert counted only inside the window.

### token-table-trim

This is audit item 3's table fix. Own `token_usage_render.py` and `plugin/tests/test_token_usage.py`.

In `render_markdown_section`, cap "By run/dispatch" at the 15 rows with the most total input. Add one closing line: `N more; run agent-ops usage --since <window>`. Leave `render_human_summary`, which is what `agent-ops usage` prints, unchanged, so the full table stays one command away. Test the cap, the closing line and a report with 15 or fewer rows. This takes `latest.md` from 1,140 lines to about 490.

### spawn-wait-event

This is audit item 4. Own `spawn.py`, `dispatch_batch.py` and `plugin/tests/test_spawn.py`.

Add `SpawnPending(SpawnError)` and raise it for the not-claimed-yet wait at `spawn.py:490-495`. In `dispatch_batch.py:117`, log `tick-spawn-pending` for it and keep `tick-spawn-failed` for every other error. Callers that catch `SpawnError` keep working, because the new class is a subclass. Garden stops counting the wait as a failure with no garden change, because it counts only the kinds in `_ALERT_KINDS`. Test both event kinds and the unchanged return value.

### cleanup-reasons

This is audit item 5. Own `cleanup.py` and `plugin/tests/test_cleanup.py`.

In `append_markdown`, after the summary line, group `worktrees_refused` by the reason after `: ` and list the five largest groups with counts, such as `refused: 120 active, 40 dirty, 12 locked`. Entries with no `: `, such as `store unreadable`, count as their own reason. Leave `summary_line` and the JSON shape unchanged. Test the grouping, the top-five cut and an empty list.

### docs-fixes

This is audit doc fixes A, B and C, apart from the skill lines that `chat-from-brief` owns. Own these files:

- `docs/plans/2026-12-13-chat-workspace.md`.
- A new `docs/features/chat.md`.
- `docs/features/README.md`.
- `docs/features/deterministic-cleanup.md`.

The fixes:

- **A, the chat docs.**
  - In the chat plan, set the status to show that phase 1 shipped in 0c982ba and that this plan carries phases 2 and 3.
  - Replace "no product code" with what shipped.
  - Make lines 47 and 120 and Q3 match the code: chats take focus by default, and `--no-focus` keeps it.
  - Write `docs/features/chat.md` from the feature template. Prove `chat SUBJECT`, `chat list`, reopening and `--from-brief` with this branch's `plugin/scripts/agent-ops` on a disposable Herdr server, and record the commit used.
- **B, the feature index.** Add the chat row to `docs/features/README.md`, and drop the spelled-out count, so the sentence cannot go stale again.
- **C, the cleanup page.** In `deterministic-cleanup.md`, keep the shipped unit's command and add that a host may replace it with a drop-in. Give omarchy-main's drop-in, which runs `clean --apply --host-sessions` and then `clean-scratch --apply`, as the example.

Run `agent-practice-docs reindex` before `just docs`.

## Audit items this plan leaves out

- **Item 2, dead-tmp cleanup:** handled with the follow-ups of dispatch d-20261214-0921-e8bf.
- **Item 6, authority enforce mode:** owner tier.
- **Item 7, flagging modules whose budgets keep being raised:** not in the list practice:ovr asked to fold. This plan adds 15 raises of its own, which is the pattern that item describes, so the lead may want to weigh it.

## Grants and decisions needed before the run starts

1. **A `plan-budget` grant for this plan:** target `docs/plans/2026-12-14-garden-comms-chat.md`.
2. **Fifteen `limit-weakening` grants, one per raised row of the module table:**
   - `module.agent_ops.garden.budget_lines->880`
   - `module.tests.garden.budget_lines->660`
   - `module.agent_ops.message.budget_lines->1525`
   - `module.tests.message-pointer.budget_lines->280`
   - `module.agent_ops.handoffs.budget_lines->785`
   - `module.tests.handoffs.budget_lines->640`
   - `module.agent_ops.interactive.budget_lines->595`
   - `module.agent_ops.dispatch_worktree.budget_lines->795`
   - `module.tests.dispatch_worktree.budget_lines->610`
   - `module.agent_ops.chat.budget_lines->520`
   - `module.agent_ops.oversee.budget_lines->1110`
   - `module.tests.relabel.budget_lines->595`
   - `module.agent_ops.workers.budget_lines->1280`
   - `module.tests.spawn.budget_lines->965`
   - `module.tests.cleanup.budget_lines->400`

   Each needs a decision brief and an independent expert brief, recorded with `agent-ops decisions sprawl-grant`.
3. **No owner-tier grant.** There is no new module, third-party dependency, new edge or destructive delete. The guardrail pass starts build workers through the existing dispatch command and queue. It deletes nothing.
4. **A later owner step, outside this run:** installing and enabling `agent-garden-escalate.timer` on omarchy-main after the smoke test passes.

## Open questions for the lead

- **Q1:** Should the escalation pass also cover divisions other than agent-practice? This plan wires only `--escalate agent-practice`, as ordered. The flag takes any division.
- **Q2:** May the guardrail pass start build workers on its own, at most one per pass? This plan says yes, as a proof of concept the lead can turn off by reverting `guardrail-pass`. Its fallback is a `decision` brief, never a `blocker`, because a blocker would hold unrelated merges in the division's queue.
- **Q3:** Should the `skills:` threshold be 95%? It fires now for `oversee`, which is a true warning, but it will repeat each pass until that skill shrinks.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | New files join `agent_ops.garden` and `tests.garden`. |
| New external services or daemons | 0 | 0 | 0 | The new systemd user timer starts a one-shot `agent-ops garden` command, like the existing garden timers; no process stays running. |
| New protocols or wire formats | 0 | 0 | 0 | `escalation-<division>.json` is local state that only the garden escalation and guardrail files read. The `tick-spawn-pending` event follows the existing event format. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines, estimated | 1300 | 1255 | 0 | About 445 source and 645 test lines across twelve code units, as the module table shows, plus about 165 lines of docs. |

## Library search

Not needed: the work reads Herdr, systemd and host plugin CLIs through the existing runner, stores a small JSON file with the existing atomic write, and files briefs through `agent_ops.briefs`. No runtime library is needed.
