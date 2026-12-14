---
kind: plan
status: draft
date: 2026-12-14
last_verified: 2026-12-14
level: I1
---

# Garden comms detectors, interactive sweep and chat phases 2 and 3 (Neon)

Teach garden to report comms failures, Herdr pane drops and provider drift, add a 2-hour agent-practice escalation pass and guardrail pass, fix the interactive tab sweep, trim digest noise, and finish `agent-ops chat` phases 2 and 3.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-14
- **Read when:** running the 11-unit parallel Neon slice of [garden comms and chat](2026-12-14-garden-comms-chat.md) for owner order h-20261214-0939-bd9b and audit brief b-20261214-0944-d885, changing garden detectors, escalation, guardrails, outcome metrics, token tables, spawn wait events, cleanup refusal reasons, the interactive tab sweep or `agent-ops chat`, or applying this plan's Sprawl raises.
- **Search terms:** garden detectors, comms failures, ack failure, agent_session, provider parity, skill size drift, worktree conflict noise, escalation pass, guardrail pass, outcome metrics, revert rate, spawn wait event, cleanup refusal reasons, old provider snapshots, prune-agent-prose, chat from-brief, chat layout pin.
- **Relates to:** [garden comms and chat](2026-12-14-garden-comms-chat.md), [chat workspace plan](2026-12-13-chat-workspace.md), [standing handoffs](../features/standing-handoffs.md), [deterministic cleanup](../features/deterministic-cleanup.md) and [installer smoke](../features/installer-smoke.md).

## Goal

This plan is the ready-to-run 11-unit parallel Neon slice derived from [garden comms and chat](2026-12-14-garden-comms-chat.md). Every unit here already has its Sprawl cap granted and has no open blockers. Every unit sets `skeleton = yes` (because `agent-practice-sprawl` requires at least one skeleton row on multi-unit plans, and `agent-ops` allows all skeleton units whose `depends_on` are met to run concurrently) so all nine independent units run in parallel immediately on approval and the two dependent units start as soon as their own prerequisites merge.

Owner order h-20261214-0939-bd9b, given 2026-12-14 at 04:39 EST, has three parts. This slice covers the ready build work from parts 1 and 2 together with the ready findings folded in from audit brief b-20261214-0944-d885 (items 1, 3, 4, 5, 8 and the skill-line part of doc fix A) and oversee audit brief b-20261214-0944-2548 (old provider snapshots and prune-agent-prose in the outer loop):

1. Teach garden to report comms failures, live Herdr pane drops, provider parity, old provider snapshots and skill-size drift, collapse stale worktree conflict noise, trim the per-dispatch token table, report revert rate and responsiveness, and run an automatic 2-hour pass that escalates persistent findings to agent-practice and starts a guardrail or prune-agent-prose worker at level 3.
2. Fix exited tracked tabs in the interactive sweep, log the benign spawn wait separately from spawn failures, show cleanup refusal reasons in the garden digest, and finish `agent-ops chat` phases 2 and 3.

Four units from [garden comms and chat](2026-12-14-garden-comms-chat.md) are intentionally excluded from this slice:

- `desk-pointer` — already landed on master at commit `e3cc093`, together with its Sprawl raises and the new garden file paths.
- `digest-order` — deferred while the `tests.context_filtering` cap raise (635 to 660) awaits a grant.
- `tmp-pane-dirs` — deferred because `tests.cleanup` has no test room left under 510 after `cleanup-reasons`.
- `docs-fixes` — deferred because it depends on `digest-order`.

Items 6 and 7 from b-20261214-0944-d885 and the other audit points not taken here remain in `docs/plans/2026-12-14-garden-followups.md`.

This document is the plan only. No product code is in this change.

## Architecture

All new detectors live in `agent_ops.garden`, which may already import `agent_ops.wake`, `agent_ops.divisions` and the subprocess runner they need. So no detector adds an import edge. The escalation pass is a new `--escalate DIVISION` flag on `agent-ops garden`. It runs after the normal sweep, compares this pass's system findings with the last pass and files deduplicated briefs. A new systemd user timer runs it every 2 hours from the installed snapshot. At level 3, a guardrail pass starts one build worker to add a check for the finding, so repeated failures turn into checks rather than prose. A new outcomes section puts revert rate and responsiveness beside the token tables. The spawn wait event stays in `agent_ops.workers`, the refusal reasons in `agent_ops.cleanup`, the token table trim in `agent_ops.token_usage`, the sweep fix in `agent_ops.interactive`, the conflict window in `agent_ops.dispatch_worktree`, and the chat work in `agent_ops.chat` and `agent_ops.oversee`.

## Tech Stack

Python with the existing pytest harness and fake Herdr runners, Bash for the installer and its smoke test, and systemd user units. Agent Practice Sprawl budgets apply.

## Global Constraints

- Build each piece as a working proof of concept first, with no new gates.
- Prove the new timer in `tests/install-smoke.bash` first. Install it live only after that test passes, as the separate step in the section on installing the escalation timer live. Owner order b-20261214-1007-59c8 authorizes the build, the checks and that live install.
- Systemd units link to the copied, immutable snapshot under `~/.local/share/agent-practices/host-providers/agent-practice-ops/<commit>`, never to a working tree. No hot reload.
- Never move, relabel or close a pane, tab or workspace that the code under change did not create, except the interactive sweep's existing close rule.
- Keep `plugin/skills/oversee/SKILL.md` at or under 24,000 bytes.

## What the evidence shows today

These were measured on omarchy-main on 2026-12-14 between 04:40 and 05:00 EST, at master commit 85e4871. The desk inbox pointer fix and `handoff-ack-refused` logging (`desk-pointer`) have since landed at `e3cc093`.

### Garden has no comms, pane-drop or provider detectors

`garden._host_findings` reports blocked Herdr agents, failed systemd units, event counts, ledger incidents, unfinished interactive handoffs, worktree conflicts and the nightly review. None of the failures below appears in `garden/latest.md`. Nothing reports:

- Owed pointers, unread inbox notices, or `handoff-ack-refused` events (now logged by `handoffs_cli.py` from `e3cc093`, but not yet in `garden_scan._ALERT_KINDS`).
- Missing `agent_session` on agy panes. `herdr pane list` shows it on all 38 Claude, 14 Codex and 3 Grok panes, and on none of the 25 agy panes.
- Desk or chat tabs left without a live agent.
- Host providers installed at different Agent Ops revisions, unused provider snapshots, or a shipped skill nearing the 24,000-byte limit.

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
- **Skill line from Doc fix A:** `plugin/skills/oversee/SKILL.md:81` still sends owner collaboration to `int:` tabs on `<short>:ovr`. Unit `chat-from-brief` updates that line. The other doc fixes (plan/feature pages and index/cleanup docs) stay with deferred unit `docs-fixes` in [garden comms and chat](2026-12-14-garden-comms-chat.md).

### What the oversee audit added, rechecked here

Brief b-20261214-0944-2548 was rechecked on omarchy-main at about 05:10 EST. Two of its findings are in this slice:

- **Old provider copies pile up.** `~/.local/share/agent-practices/host-providers/agent-practice-ops` holds 75 commit snapshots and 22 agy bundles, 590 MB in all. Nothing reports which ones no host still uses.
- **No outer loop runs.** No timer, tick or script starts garden-guardrails or prune-agent-prose. The 108 `--mode garden` dispatches the audit counted over 5 days are dirty-checkout cleanups.

Its other two unmerged findings — severity ordering for failed user units (`digest-order`) and unregistered `pane-tmpdirs.json` / unguarded dead-PID sweep (`tmp-pane-dirs`) — remain in [garden comms and chat](2026-12-14-garden-comms-chat.md).

## Module sizes and the raises this plan needs

Sizes come from `agent-practice-sprawl measure --json` at commit 85e4871, re-measured at master 18b9fd5 after d-20261214-0921-e8bf merged. Each unit's growth is an estimate of source and test lines.

| Module | Current / budget | Unit | Estimated growth | New budget |
| --- | --- | --- | --- | --- |
| `agent_ops.garden` | 523 / 530 | `garden-detectors`, `garden-escalation`, `guardrail-pass`, `outcome-metrics` | about 155, 75, 55 and 65 source lines | 880, granted |
| `tests.garden` | 261 / 261 | `garden-detectors`, `garden-escalation`, `guardrail-pass`, `outcome-metrics` | about 175, 90, 55 and 70 test lines | 660, granted |
| `agent_ops.interactive` | 550 / 550 | `sweep-exited-tabs` | about 12 source and 30 test | 595, granted |
| `agent_ops.dispatch_worktree` | 746 / 760 | `conflict-window` | about 14 | 760, no raise |
| `tests.dispatch_worktree` | 576 / 577 | `conflict-window` | about 30 | 610, granted |
| `agent_ops.chat` | 413 / 420 | `chat-from-brief` | about 30 source and 70 test | 520, granted |
| `agent_ops.oversee` | 1102 / 1102 | `chat-layout-pin` | about 4, offset by about 4 saved | 1102, no raise |
| `tests.relabel` | 578 / 579 | `chat-layout-pin` | about 12 | 590, granted |
| `agent_ops.workers` | 1271 / 1271 | `spawn-wait-event` | about 6 | 1277, granted |
| `tests.spawn` | 943 / 945 | `spawn-wait-event` | about 20 | 965, granted |
| `agent_ops.cleanup` | 1529 / 1529 | `cleanup-reasons` | about 10 | 1559, granted |
| `tests.cleanup` | 490 / 496 | `cleanup-reasons` | about 20 | 510, granted |
| `agent_ops.token_usage` | 1859 / 1950 | `token-table-trim` | about 8 | fits, no raise |
| `tests.token_usage` | 431 / 496 | `token-table-trim` | about 15 | fits, no raise |

All caps listed as granted are recorded in lead decision b-20261214-1023-3e7f (expert review b-20261214-1022-93cc), with the `agent_ops.cleanup` and `tests.cleanup` caps from lead decision b-20261214-1035-2142 (expert review b-20261214-1034-0a17). Each unit must fit them. `garden-detectors`, `guardrail-pass` and `outcome-metrics` were trimmed by 10, 5 and 5 source lines, and `garden-detectors` and `guardrail-pass` by 5 test lines each, to fit 880 and 660. The tightest units in this slice are:

- `chat-layout-pin`, which must save in `_label_aliases` what the pin adds to `compute_order`.
- `cleanup-reasons`, which takes up to 20 test lines under 510; keeping it tighter preserves room for deferred `tmp-pane-dirs`.

No unit adds a module, a third-party dependency or an import edge. Commit `e3cc093` already applied the `desk-pointer` caps (`agent_ops.message` 1522, `tests.message-pointer` 280, `tests.handoffs` 620) and registered the new garden file paths in `agent-practice-sprawl.toml`:

- `plugin/scripts/agent_ops/garden_comms.py`, `garden_providers.py`, `garden_escalate.py`, `garden_guardrails.py` and `garden_outcomes.py`, in `agent_ops.garden`.
- `plugin/tests/test_garden_escalate.py`, `test_garden_guardrails.py` and `test_garden_outcomes.py`, in `tests.garden`.

`agent_ops.garden` grows from 523 to about 873 lines, about 67%. That is the largest cost in this plan. The new code stays within the module's charter, which is auditing state into digests, and it adds no import edge. `garden_outcomes.py` reads handoff JSON rows through `divisions.read_json_list`, as `garden_prune_handoffs.py` does, rather than importing `agent_ops.handoffs`. Each signal keeps its own file, so a later split into a separate module can move them unchanged.

Docs, Bash files under `scripts/` and `tests/`, the systemd units and `SKILL.md` are outside Sprawl's `source` globs, so they need no budget.

## Units

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| conflict-window | Collapse worktree conflict findings older than 72 hours into one line | agent_ops.dispatch_worktree, tests.dispatch_worktree | - | yes | `just test plugin/tests/test_dispatch_worktree.py plugin/tests/test_garden.py` |
| garden-detectors | Report comms failures, Herdr pane drops, provider parity and skill-size drift | agent_ops.garden, tests.garden, unassigned | - | yes | `just test plugin/tests/test_garden.py plugin/tests/test_skill_size.py` |
| garden-escalation | Add the 2-hour agent-practice escalation pass and its timer | agent_ops.garden, tests.garden, unassigned | - | yes | `just test plugin/tests/test_garden_escalate.py` |
| sweep-exited-tabs | Close tracked interactive tabs whose agent is gone and prune reused ones | agent_ops.interactive | - | yes | `just test plugin/tests/test_interactive.py plugin/tests/test_chat.py` |
| chat-from-brief | Add chat --from-brief, build mode with one repo, and owner chat isolation | agent_ops.chat, unassigned | - | yes | `just test plugin/tests/test_chat.py plugin/tests/test_skill_size.py` |
| chat-layout-pin | Pin the chat workspace first among interactive workspaces | agent_ops.oversee, tests.relabel | - | yes | `just test plugin/tests/test_layout_auto.py` |
| guardrail-pass | Start one guardrail build worker for a finding that reaches level 3 | agent_ops.garden, tests.garden, unassigned | garden-escalation | yes | `just test plugin/tests/test_garden_guardrails.py plugin/tests/test_garden_escalate.py` |
| outcome-metrics | Report revert rate and responsiveness beside token volume | agent_ops.garden, tests.garden, unassigned | garden-detectors | yes | `just test plugin/tests/test_garden_outcomes.py plugin/tests/test_garden.py` |
| token-table-trim | Cap the per-dispatch token table in garden digests | agent_ops.token_usage, tests.token_usage | - | yes | `just test plugin/tests/test_token_usage.py` |
| spawn-wait-event | Log the not-claimed-yet spawn wait as tick-spawn-pending | agent_ops.workers, tests.spawn | - | yes | `just test plugin/tests/test_spawn.py` |
| cleanup-reasons | Print cleanup refusal reasons in the garden digest | agent_ops.cleanup, tests.cleanup | - | yes | `just test plugin/tests/test_cleanup.py` |

## Integrator paths

- `agent-practice-sprawl.toml`

## Integrator config writes

- `agent-practice-sprawl.toml`

## How the units run together

Nine of the eleven units have no dependency, and every unit sets `skeleton = yes` so no unit blocks another except through `depends_on` while still satisfying Sprawl's skeleton-row check. All nine independent units can run in parallel immediately on approval. Two wait only for their direct prerequisite:

- `guardrail-pass` waits for `garden-escalation`, because it edits `garden_escalate.py`.
- `outcome-metrics` waits for `garden-detectors`, because it edits `garden.py`.

### Prerequisites already on master

Dispatch d-20261214-0921-e8bf merged into master as `401cdd8`, putting `folder_trust_toml.py` in `agent_ops.codex_trust` and setting `agent_ops.dispatch_worktree` to 760. Commit `e3cc093` landed `desk-pointer` and registered the new garden file paths in `agent-practice-sprawl.toml`. Every unit starts from `e3cc093` or later, with no `units block` step. Each unit check runs only its own tests, so a unit passes before the Sprawl raises land.

The integrator owns `agent-practice-sprawl.toml`. Right after `units init`, and before the first tick spawns workers, it commits the granted cap raises for these eleven units to the integration branch. Each raise carries its grant's brief ID in a comment, in the style of the existing comments. After all eleven units merge, the integrator runs `just ci` once on the integration branch.

## Work and acceptance checks by unit

No two units that run at the same time write the same file. The four garden units share a module. Only the pairs joined by `depends_on` share a file, and they run one after the other. No unit writes `agent-practice-sprawl.toml`.

### garden-detectors

Own `garden.py`, `garden_scan.py`, `garden_host.py`, the new `garden_comms.py` and `garden_providers.py`, and `plugin/tests/test_garden.py`. Wire each detector into `garden._host_findings`. Each finding starts with a fixed prefix, so `garden-escalation` can key on it without importing these files.

- **`comms:` findings, in `garden_comms.py`:**
  - A pointer mark older than 30 minutes, with its queue, its target and whether `divisions.find_desk` resolves the target or the queue to a desk.
  - Inbox notices unacknowledged for over 2 hours, counted by queue.
  - A queue named `agent:<x>` whose `<x>` resolves to a configured division, which shows a split inbox.
- **Refused acks.** Add `handoff-ack-refused` to `garden_scan._ALERT_KINDS`, so the events that `desk-pointer` (landed at `e3cc093`) logs are counted. Leave `tick-spawn-pending`, from unit `spawn-wait-event`, out of that set.
- **`herdr:` pane drops, in `garden_host.py`.** Read `herdr pane list` and `herdr workspace list` once each.
  - A tab in `oversee`, a `<short>:ovr` workspace or `chat` whose pane has no agent, or whose agent status is `unknown`.
  - A count of agy panes with no `agent_session`, as one line.
- **`providers:` and `skills:`, in `garden_providers.py`:**
  - Compare the Agent Ops revision each host has installed with the revision of the `agent-ops` command link. Read the Claude marketplace path from `claude plugin marketplace list --json`, the Grok and agy entries from `grok plugin list --json` and `agy plugin list --json`, and the Codex marketplace name from `codex plugin marketplace list --json`. Report a host that differs or cannot be read, not a host that is absent.
  - Report any `SKILL.md` in the installed snapshot over 95% of 24,000 bytes, which is 22,800 bytes. Today that reports `oversee` at 23,343 bytes. The lead kept the 95% threshold.
  - Report old copies, the step the research calls cleaning old copies. Count the snapshots and agy bundles under `host-providers/agent-practice-ops` that neither the command link nor any host uses, with their total size, as one `providers:` line. Delete nothing. Deleting snapshots is not covered by the carve-out for dead `/tmp/agent-ops` pane folders, so it stays with the owner.

All Herdr and host CLI calls go through the existing `ExecFn`, so tests use fake runners. Cover each finding, its absence, and an unreadable CLI answer, which yields no finding and no crash.

### garden-escalation

Own `garden_cli.py`, the new `garden_escalate.py`, `plugin/tests/test_garden_escalate.py`, two new units `plugin/systemd/agent-garden-escalate.service` and `plugin/systemd/agent-garden-escalate.timer`, `scripts/install.bash` and `tests/install-smoke.bash`.

The command is `agent-ops garden --since 2h --escalate DIVISION`. Register `--escalate` in `garden_cli.configure_parser`. In `cmd_garden_args`, set the digest path with `dataclasses.replace(opts, output=...)` on the existing `GardenOptions.output` field, so `garden_report.py` and the rest of `agent_ops.divisions` stay untouched. The command runs the normal unscoped sweep, so the host detectors run, and it writes `garden/escalate-<division>.md` instead of `latest.md`. Then it compares the system findings with `garden/escalation-<division>.json`. Each finding's key is its text with counts such as `x21` removed. A finding climbs one level each time it appears in consecutive passes:

1. **First pass:** it is in the digest only.
2. **Second consecutive pass:** about 2 hours later, it goes into one `info` brief to DIVISION that lists every finding newly at this level. The brief is deduplicated with `briefs.find_info_brief` and keyed by the pass.
3. **Third consecutive pass:** a `decision` brief asks the lead to choose a guardrail under the garden-guardrails skill, layer 1 to 3. There is one brief per finding key, and it is never refiled while open. Unit `guardrail-pass` later replaces this brief with a guardrail worker. Put the level 3 action in one function, so that unit changes one call.

A finding that misses a pass drops back to the first level. Escalation reads only system findings, never division briefs, so it cannot echo its own briefs.

The timer runs the service 20 minutes after startup and then every 2 hours. The service runs `%h/.local/bin/agent-ops garden --since 2h --escalate agent-practice`. Add a `--garden-escalate-timer` installer flag, modeled on `--cleanup-timer`. It links both units into the snapshot without enabling them, and `--uninstall` removes them. `refresh_systemd` already relinks existing links to each new snapshot.

Test the level climb, the drop back, dedupe across reruns, and a dry run that files nothing. Extend `tests/install-smoke.bash` to link, refresh and unlink the new units in its scratch home.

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

Own `dispatch_worktree.py` and `plugin/tests/test_dispatch_worktree.py`. This is also audit item 3's window fix, at `dispatch_worktree.py:147-158`. It depends on no unit. It must fit `agent_ops.dispatch_worktree` 760, which has 14 lines free at 746, and `tests.dispatch_worktree` 610, which has 34 free at 576.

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

Own `layout_order.py` and `plugin/tests/test_layout_auto.py`. This is phase 3 of the chat workspace plan, and the owner's order settles its question Q2 in favor of a pin. In `compute_order`, place `chat` first in the interactive block, ahead of other unmanaged workspaces, keeping the rest in their relative order. `agent_ops.oversee` gets no raise, so make room by tightening `_label_aliases`, for example by building the two alias pairs without the nested tuple. The module must stay at or under 1102, and the tests at or under the granted 590. Test that it lands between `oversee:ao` and the first `<short>:ovr`, and that other unmanaged workspaces keep their order. The auto pass already runs after `chat`, through `_AUTO_AFTER`.

### guardrail-pass

This is audit item 1. Own the new `garden_guardrails.py` and `plugin/tests/test_garden_guardrails.py`. Change only the level 3 call in `garden_escalate.py`.

At level 3, instead of the decision brief, start one build worker with `agent-ops dispatch <repo> "<task>" --mode build --division <division>`. Run it through the garden `ExecFn`, so no import edge is added. `<repo>` is the division's own repo from its configuration, which for agent-practice is `agent-practice-ops`.

The task text names the finding, its first-seen time and its pass count. It picks the skill by the finding's prefix, which makes this the outer loop for both skills:

- For a `skills:` finding, the worker follows the prune-agent-prose skill on that skill file and moves enforceable prose into lints or tests until it is back under the threshold.
- For every other finding, the worker follows the garden-guardrails skill and adds the lowest layer check that would have caught it. The worker files its own gate brief, so deterministic integration and the lead's review work as for any build dispatch.

Limits:

- At most one dispatch per pass.
- At most one dispatch per finding key in 7 days, recorded in `escalation-<division>.json`.
- The dispatch queue's admission rules still apply.
- If the dispatch command fails, file the old `decision` brief instead.

After a dispatch, file one `info` brief that names the finding and the dispatch ID.

Test six cases with a fake `ExecFn`:

- One dispatch at level 3.
- No second dispatch in 7 days.
- One dispatch per pass when several findings reach level 3.
- A prune-agent-prose task for a `skills:` finding.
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

In `append_markdown`, after the summary line, group `worktrees_refused` by the reason after `: ` and list the five largest groups with counts, such as `refused: 120 active, 40 dirty, 12 locked`. Entries with no `: `, such as `store unreadable`, count as their own reason. Leave `summary_line` and the JSON shape unchanged. Test the grouping, the top-five cut and an empty list. Budget: about 10 source lines in `agent_ops.cleanup` and about 20 test lines in `tests.cleanup`. Use fewer test lines if you can, so room stays available when deferred `tmp-pane-dirs` runs later.

## Deferred units and follow-up plan

- `desk-pointer` already landed at `e3cc093`.
- `digest-order`, `tmp-pane-dirs` and `docs-fixes` stay in [garden comms and chat](2026-12-14-garden-comms-chat.md) until their open Sprawl grants and dependencies clear.
- Items 6 and 7 from b-20261214-0944-d885, and the audit points neither plan takes, remain in `docs/plans/2026-12-14-garden-followups.md`.

## Installing the escalation timer live

Owner order b-20261214-1007-59c8 authorizes the live install. practice:ovr runs it after the run merges and `tests/install-smoke.bash` passes on the integration branch. It is a user timer, so it needs no root access.

1. Install Agent Ops from the merged commit with `./install.sh`, which copies a new snapshot under `~/.local/share/agent-practices/host-providers/agent-practice-ops/<commit>`.
2. Run `./install.sh --garden-escalate-timer` to link `agent-garden-escalate.service` and `agent-garden-escalate.timer` into that snapshot.
3. Run `systemctl --user daemon-reload` and `systemctl --user enable --now agent-garden-escalate.timer`.
4. Check `systemctl --user list-timers agent-garden-escalate.timer` and that both unit links resolve into the snapshot, not a working tree.
5. After the first run, check that `garden/escalate-agent-practice.md` and `garden/escalation-agent-practice.json` exist and that the journal shows no error.

To undo it, run `systemctl --user disable --now agent-garden-escalate.timer` and then `./install.sh --uninstall --garden-escalate-timer`.

## Grants and decisions

Lead decision b-20261214-1023-3e7f, on expert review b-20261214-1022-93cc, recorded the Sprawl grants for this plan. Lead decision b-20261214-1035-2142, on expert review b-20261214-1034-0a17, replaced its cleanup caps. Commit `e3cc093` already applied the `desk-pointer` caps (`agent_ops.message` 1522, `tests.message-pointer` 280, `tests.handoffs` 620) and the new garden file paths. The remaining granted caps for the integrator to write in `agent-practice-sprawl.toml` are:

- `agent_ops.garden` 880 and `tests.garden` 660.
- `agent_ops.interactive` 595.
- `tests.dispatch_worktree` 610.
- `agent_ops.chat` 520.
- `tests.relabel` 590.
- `agent_ops.workers` 1277 and `tests.spawn` 965.
- `agent_ops.cleanup` 1559 and `tests.cleanup` 510, from b-20261214-1035-2142.

The same decision gives `agent_ops.oversee` and `agent_ops.dispatch_worktree` no raise. The integrator writes these caps exactly.

No new import edge is needed. The folder-trust move ran in d-20261214-0921-e8bf, under edge grant b-20261214-0445-9993.

No Sprawl grant or decision is open for the eleven units in this slice. The overseer redesign approvals for these modules are recorded in [garden comms and chat](2026-12-14-garden-comms-chat.md).

Nothing here is owner tier. There is no new module, no third-party dependency and no destructive delete:

- The guardrail pass starts build workers through the existing dispatch command and queue, and deletes nothing.
- The old-snapshot detector only reports.

The live timer install is a lead-run step after the smoke test passes, authorized by owner order b-20261214-1007-59c8. The section on installing the escalation timer live gives the steps.

## Lead answers

practice:ovr answered the plan's three questions:

- **Q1, which divisions:** agent-practice only, as ordered. Other divisions can be added later; the `--escalate` flag already takes any division.
- **Q2, automatic guardrail workers:** yes. The pass starts at most one guardrail build worker per pass, as a proof of concept the lead can revert by reverting `guardrail-pass`. Its fallback is a `decision` brief, never a `blocker`, because a blocker would hold unrelated merges in the division's queue.
- **Q3, the `skills:` threshold:** 95% stays.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | New files join `agent_ops.garden` and `tests.garden` (paths registered in `e3cc093`). |
| New external services or daemons | 0 | 0 | 0 | The new systemd user timer starts a one-shot `agent-ops garden` command, like the existing garden timers; no process stays running. |
| New protocols or wire formats | 0 | 0 | 0 | `escalation-<division>.json` is local state that only the garden escalation and guardrail files read. The `tick-spawn-pending` event follows the existing event format. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines, estimated | 1500 | 1017 | 0 | About 430 source and 587 test lines across eleven code units, as the module table shows. |

## Library search

Not needed: the work reads Herdr, systemd and host plugin CLIs through the existing runner, stores a small JSON file with the existing atomic write, and files briefs through `agent_ops.briefs`. No runtime library is needed.
