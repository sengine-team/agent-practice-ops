---
kind: plan
status: draft
created: 2026-12-18
last_verified: 2026-12-18
---

# Enforce owner-question, ready-work and cleanup rules in code

Add four guards the owner asked for after agents kept ignoring the written rules. A hook refuses an owner question unless `agent-ops decisions qualify` recorded it as owner-required under an owner-tier class. `agent-ops handoff ack` refuses a ready-work check unless the leader cites the dispatches it launched or hold evidence that names exact files. A new `agent-ops dispatch-cleanup` command performs the existing worktree-removal carve-out safely. The garden counts every refusal per division. This plan is the design only; implementation is a separate dispatch.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** implementing or changing the owner-question guard, the ready-work acknowledgment guard, `agent-ops dispatch-cleanup`, or the garden guard-refusal count.
- **Search terms:** determinism guards, AskUserQuestion guard, ask_question, decisions qualify, reserved class, owner-tier class, ready-work ack, handoff ack evidence, exact-file hold, dispatch-cleanup, worktree carve-out, guard-deny, garden violations.

## What exists today

Each guard attaches to a mechanism that already works. File evidence was read at master `197a0e4`, after `d-20261218-1453-f9d1` merged as `e3d018a`. Review `b-20261218-1551-1414` was resolved against master `e4364b8`.

- **PreToolUse deny path.** `plugin/scripts/agent_ops/hook.py:684` `_pre_tool_block` already denies a tool call for isolation (`isolation.pre_tool_reason`), shell deny rules and `message_guard.deny_reason`. All four hosts (`hosts.py:49`, `claude | codex | grok | agy`) route PreToolUse through `plugin/hooks/common/hook.py`. `HookInput.tool` and `HookInput.tool_input` (`hosts.py:88`) carry the tool name and arguments. Nothing inspects `AskUserQuestion` today.
- **Decision qualification.** `decisions qualify` (`decision_qualification.py`) stores provenance on the decision row in `decision_records.path_for_decisions()`. Provenance carries `basis` (`decision_records.py:17`), `disposition` (`authorized-route`, `division-review`, `owner-required`, line 19) and `class`. `authority.load_table()` reads `plugin/config/approval-authority.toml`; a class with `tier = "owner"` is the reserved class. `authority.qualify_refusal` (`authority.py:107`) already refuses an owner-tier class below owner disposition, but only logs it (phase 1, observe only).
- **Leader prompts ask for qualification in prose.** `oversee_target.py:95-108` tells desks to run `decisions qualify` before asking. Nothing checks it.
- **Ready-work checks.** `desk_ready.py:54` writes the notice body with an item-ID snapshot after `_ITEM_IDS_MARK` and the key `ready-work:<division>:<fingerprint>`. `merge_hold_gate.ready_work_keys` (`merge_hold_gate.py:34`) treats the check as covered when an open decision brief has that key on its own line or an open hold uses it as its key. The leader then runs `agent-ops handoff ack`, which `handoffs_cli._ack_one` (`handoffs_cli.py:104`) and `handoff_reminders.ack_batch_items` (`handoff_reminders.py:84`) accept with no evidence. `--new` and `--all` acknowledge every notice at once.
- **Holds.** `merge_holds.Hold` has `key`, `reason`, `detail` and `source`. `agent-ops hold add KEY --reason ...` creates one.
- **Worktree removal carve-out.** `plugin/skills/oversee/SKILL.md:118` lets a worker remove a clean dispatch worktree whose HEAD equals its base and that no live process uses as cwd, with its branch, idle shell pane and `dispatch-worktrees.json` record, without `--force`. It is done by hand today (brief `b-20261218-1506-ca37`). The pieces exist: `dispatch_stale.stale_or_error` and `_clean_head` (`dispatch_stale.py:77,103`), `cleanup_git.remove_worktree_and_branch` and `delete_merged_branch` (`cleanup_git.py:151,184`), `cleanup_prune.pre_delete_refusal`, `cleanup_live.live_herdr` (live pane cwds), `host_clean_panes._agentless` (`host_clean_panes.py:29`), `dispatch_worktree_store.dispatch_lock` and `dispatch_worktree_store.finish_records(..., "reaped", ...)` (`dispatch_worktree_store.py:156,186`). The bulk `agent-ops cleanup` path sets `allow_force_prune=True` (`cleanup.py:207`), so it is not a safe single-dispatch tool.
- **Orchestration gate.** `sidecars.require_orchestrator` (`sidecars.py:83`) refuses every command for dispatched workers, which is why the carve-out's worker could not run cleanup.
- **Event counting.** `runs.log_event` appends to `events.jsonl`. `garden_scan.scan_events` (`garden_scan.py:58`) already counts `authority-would-refuse` per division and `handoff-ack-refused` as an alert kind.

## Guard 1: owner questions need a qualified owner-tier decision

**Trigger.** PreToolUse whose tool is `AskUserQuestion` on Claude. The agy, Codex and Grok question tools are added only after the isolated harness below shows the host emits PreToolUse for its question tool, honors the deny and offers a hidden field for the decision ID. Until then those hosts are listed as uncovered in the garden output, not silently passed.

**Who is checked.** Route-mode leaders (`isolation.is_leader`), General Staff (`oversee`), and non-interactive dispatched workers. Exempt: interactive dispatch tabs (`AGENT_OPS_INTERACTIVE=1`), owner chat sessions (`sidecars.is_chat_session`), and independent sessions with no `AGENT_RUNS_MODE`. The owner talks to those directly, and their rule is to use the question tool.

**Rule.** The call is allowed only when all of these hold:

1. The call carries exactly one decision ID in a field the owner does not see. On Claude it goes in `metadata.source` as `agent-ops-decision:<id>`. This keeps internal IDs out of owner text, as the owner asked. No visible field, such as the question `header`, ever carries the ID. agy stays uncovered, like Codex and Grok, until the host harness proves `ask_question` has a hidden field and honors a PreToolUse deny.
2. The decision row exists and `decision_records.open_question(row)` and `eligible(row)` are true.
3. `has_provenance(row["provenance"])` is true, and either the disposition is `owner-required` or the basis is `owner-choice`.
4. The provenance `class` names a row in `approval-authority.toml` whose `tier` is `owner`.
5. A dispatched worker is refused in every case, with the reason "file a decision brief; the lead asks the owner".

**Refusal text** names the next command, for example `agent-ops decisions qualify <id> --basis reserved-action --disposition owner-required --class <owner-tier class> ...`, or says which class tier blocked it.

**Failure handling.** If the decision store or authority table cannot be read, the guard refuses and logs `guard-error`. Refusing a question loses nothing: the leader can still file a decision brief. A crash inside the hook still exits 0 (`hook.main`), so a bug cannot block other tools.

**Modes.** `[guards] owner_question = "enforce" | "observe" | "off"` in `~/.config/agent-ops/config.toml`, default `enforce`. Observe logs `guard-would-deny` and allows. This is the owner's escape hatch, not a staged rollout.

**Call site.** One line in `hook._pre_tool_block`, after the isolation check: `reason = reason or guards.owner_question_reason(host, environ, call.tool, call.tool_input)`. `hook.py` is not touched by any active dispatch.

**Prompt text.** Update the question sentence in `oversee_target.py:106-107` and `route_spawn.py:93` to say where the decision ID goes. Active dispatch `d-20261218-1538-9e49` edits `oversee_target.py`, so that line waits for it to merge.

## Guard 2: ready-work acknowledgments need evidence

**Trigger.** `agent-ops handoff ack` on an inbox notice whose body starts with the ready-work check prefix (`desk_ready.READY_WORK_MARK`). Other notices are unchanged.

**New flags on `handoff ack`.** `--dispatched ID` and `--hold ID`, each repeatable.

**Rule.** Every item ID in the notice's snapshot (`desk_ready._snapshot`) must be covered by one of these:

- **A cited dispatch.** The record in `dispatch-worktrees.json` exists, belongs to the acknowledging division and has status `active`, and its task text names the item ID. The task text is read from `prompts/dispatch-<id>.md`, because the record has no task field; a `--handoff` link that names the item also counts. The dispatch may have started before the notice, so work already running when the check arrived can be cited.
- **A cited hold with exact-file evidence.** The hold is open. Its `detail` holds a `files:` line of repo-relative paths and an `items:` line naming the item. Its key names an active dispatch, and every listed path appears in that dispatch's changed files: `git diff --name-only <base>...HEAD` plus `git status --porcelain` in its worktree. This proves "serialize only work that edits the same files" instead of asserting it.
- **Existing whole-check coverage.** `ready_work_keys` already contains the check's `ready-work:<division>:<fingerprint>` key, from an open decision brief or hold. This keeps the documented owner-decision route working with no new flag.

**Batch acks.** `--new` and `--all` keep acknowledging other notices. They skip ready-work checks that lack coverage and list them with the reason, and the command exits 1 if any were skipped. This matches the multi-ID path today: `handoff_reminders._ack_id_list` already exits 1 when some IDs fail. No script, hook, systemd unit or `~/.local/bin` tool calls `handoff ack --new` or `--all`; only agents run it, and the skill text in `orchestrate-run/SKILL.md:141` and `message_pointer.py:161` names single IDs. A skipped check stays in the inbox, which is the current safe state.

**Failure handling.** Unreadable dispatch, hold or brief stores, or a git failure on the cited worktree, refuse that item and log `guard-error`. The notice stays unacknowledged, which is the current safe state: the next delivery pass reminds the leader. Mode switch `[guards] ready_ack`, default `enforce`.

**Call sites.** `handoffs_cli._ack_one` and `handoff_reminders.ack_batch_items` each gain one call to `guards.ready_ack_refusal(item, evidence)`. `handoff_cli_parser.py` gains the two flags.

## Guard 3: `agent-ops dispatch-cleanup`

`agent-ops dispatch-cleanup DISPATCH_ID [--apply] [--json]` removes one dispatch's leftovers under the carve-out. Without `--apply` it prints what it would do.

**Checks, all required, in this order:**

1. The record is in `dispatch-worktrees.json` and its machine is local. A remote record is refused with the host to run it on.
2. `dispatch_worktree_store.dispatch_lock(repo, state, fail_fast=True)` is held for the rest of the command. A busy lock refuses.
3. The worktree is clean (`dispatch_stale._clean_head`), and HEAD equals the recorded `base_commit`. A worktree with any commit of its own is refused, even if those commits have landed. That matches the carve-out in `oversee/SKILL.md:118`, which covers only HEAD equal to base. Widening it to landed worktrees would need its own lead decision.
4. The dispatch agent is absent from live agents (`dispatch_launch.live_agents`).
5. No live process has its cwd inside the worktree: Herdr pane cwds from `cleanup_live.live_herdr` plus the `cleanup_prune.pre_delete_refusal` process check.
6. Every Herdr pane whose cwd is inside the worktree is agentless by `host_clean_panes._agentless`. Any other pane refuses.

**Actions with `--apply`:** close those agentless panes, then `cleanup_git.remove_worktree_and_branch` with the default guard: no `--force`, `expected_oid` set to the checked HEAD, and branch delete only when its tip is an ancestor of the base. Then `dispatch_worktree_store.finish_records({id}, "reaped", state)` and log a `dispatch-cleanup` event with the checked SHA. A record already `reaped` or `merged` with no worktree exits 0 and changes nothing, so a retry is safe. Any refusal changes nothing and exits 1 with the failed check.

**Who may run it.** Leaders, General Staff and dispatched workers. Add `dispatch-cleanup` as the one exception in `sidecars.require_orchestrator`, because the carve-out names a worker. A worker may not clean its own dispatch: the agent-absent check already refuses that.

**Home.** A new module `agent_ops.dispatch_cleanup` composes the existing functions above and adds no git logic of its own. It registers in `cli.py` next to `host-clean` (line 225).

## Guard 4: the garden counts guard refusals

Guards 1 and 2 log `guard-deny` events with fields `guard`, `division`, `role`, `host`, `code` and `session`. Observe mode logs `guard-would-deny`, and store or git failures log `guard-error`. `dispatch-cleanup` refusals log `guard-deny` with `guard = "dispatch-cleanup"`.

`garden_scan.scan_events` gains a branch that counts these as `events: guard-deny [<division>] <guard>/<code> xN`, next to the existing `authority-would-refuse` count, inside the same 24-hour window. Each division digest shows its own counts. The general digest lists hosts whose question tool is not yet covered by Guard 1. No new escalation path is added. The garden already escalates recurring findings, and the counts feed it.

## Module boundaries

- **New `agent_ops.guards`** (`guards.py`, `guards_question.py`, `guards_ready_ack.py`). It owns the decision for Guards 1 and 2 and the event fields. It reads `decision_records`, `authority`, `merge_holds`, `dispatch_worktree_store` and `desk_ready._snapshot` (to be made public as `desk_ready.snapshot_items`). It writes only events. Callers: `hook`, `handoffs_cli`, `handoff_reminders`.
- **New `agent_ops.dispatch_cleanup`.** It owns the single-dispatch carve-out. It reads `dispatch_stale`, `cleanup_git`, `cleanup_live`, `cleanup_prune`, `host_clean_panes` and `dispatch_worktree_store`. Caller: `cli`.
- **Changed, call sites only:** `hook.py` (+2 lines), `handoffs_cli.py` and `handoff_reminders.py` (+6), `handoff_cli_parser.py` (+8), `sidecars.py` (+2), `cli.py` (+3), `garden_scan.py` (+8), `desk_ready.py` (rename one function), `oversee_target.py` and `route_spawn.py` (prompt text), `config.py` (read `[guards]`).

`agent_ops.hook`, `agent_ops.garden` and `agent_ops.handoffs` are already over their Sprawl budgets (brief `b-20261218-1454-c579`), so the guard logic must not land in them. Each call site stays within a few lines.

## Not interfering with active work

File overlap was checked on 2026-12-18 against master `e4364b8`, using `git diff --name-only master...HEAD` plus `git status --porcelain` in every `dispatch-d-20261218-*` worktree. Four active dispatches touch files this plan changes:

| Dispatch | State | Files it changes that this plan also changes |
| --- | --- | --- |
| `d-20261218-1512-e132` | committed, not merged | `agent-practice-sprawl.toml`, `cli.py`, `garden_scan.py`, `docs/features/standing-handoffs.md` |
| `d-20261218-1538-9e49` | uncommitted | `oversee_target.py` |
| `d-20261218-0143-f235` | uncommitted on a base already in master | none; it edits `handoffs.py`, `handoff_store.py`, `handoffs_deliver.py`, `handoff_records.py`, `decision_routes.py` |
| `d-20261218-0846-02ec` | uncommitted | none; it edits `message_pointer.py`, whose text this plan only cites |

`d-20261218-0646-3d5d` and `d-20261218-1238-e10d` edit garden-provider and dashboard files outside this plan. No dispatch touches `hook.py`, `handoffs_cli.py`, `handoff_reminders.py`, `handoff_cli_parser.py`, `sidecars.py`, `desk_ready.py`, `config.py`, `route_spawn.py` or the new modules.

Every new module must be registered in `agent-practice-sprawl.toml`, and `dispatch-cleanup` must be registered in `cli.py` so the module is reachable and Vulture does not flag it. Both files are in `e132`. So no implementation starts before `e132` merges. Then implement in two dispatches:

1. **After `e132` merges:** both new modules with their Sprawl entries, the `cli.py` registration for `dispatch-cleanup`, Guard 1's hook call site, Guard 2's call sites in `handoffs_cli.py`, `handoff_reminders.py` and `handoff_cli_parser.py`, `sidecars.py`, `desk_ready.py`, `config.py`, the `route_spawn.py` prompt text, the `garden_scan.py` count and the `standing-handoffs.md` text for the new ack flags. Everything a module needs to be called ships with it.
2. **After `9e49` merges:** the question sentence in `oversee_target.py`.

The worker re-runs the overlap check above when it starts. Any new overlap with a planned file moves that file to a later dispatch, or the worker files a decision brief. `f235` does not block either dispatch.

## Verification

- **Unit tests** in new `tests/test_guards.py` and `tests/test_dispatch_cleanup.py`, through the public functions with real files in a temp state dir:
  - Guard 1: allowed with an owner-tier class and `owner-required`; refused with no ID, two IDs, an unknown ID, a `division-review` disposition, a lead-tier class, an answered decision or a worker caller. Interactive, chat and independent sessions are exempt. Observe mode allows and logs. An unreadable store refuses and logs `guard-error`.
  - Guard 2: a non-ready notice is unchanged. Each item is covered by a dispatch, by an exact-file hold, or by the existing key. A dispatch started before the notice is accepted. Refusals: a finished dispatch, a dispatch whose task text omits the item, another division's dispatch, a hold with a file the dispatch does not change, a released hold. A batch ack skips and reports.
  - Cleanup: dry run changes nothing. Removal succeeds for an untouched worktree. Refusals for a dirty worktree, a HEAD with its own commits even when they have landed, a live agent, a live pane cwd, a pane with an agent, a remote record and a busy lock. A second run is a no-op. No git call carries `--force`, checked by a recording runner.
  - Garden: `scan_events` counts `guard-deny`, `guard-would-deny` and `guard-error` per division and guard.
- **Batch exit code:** `--new` with one uncovered check acknowledges the other notices and exits 1.
- **Hook replay** in `tests/test_hook*.py`: a Claude PreToolUse payload for `AskUserQuestion` goes through `hook.handle` and returns a deny JSON. A Bash call in the same session is unaffected.
- **Host harness, isolated home:** for each of Claude, agy, Codex and Grok, confirm whether the host emits PreToolUse for its question tool and honors the deny, and which hidden field carries the decision ID. A host with no hidden field stays uncovered. Record results in `docs/features/determinism-guards.md`. Only proven hosts enter the tool list.
- **Mutation checks:** removing each Guard 1 condition, and the file-subset check in Guard 2, must fail a test.
- `just ci` from the repository root, after `wait-for-cpu`.
- **Live install** goes through the normal isolated test-install and then `just install`. Current leaders pick up the hook on their next tool call. No desk restart is needed.

## Implementation prerequisites

- `d-20261218-1512-e132` has merged into master.
- The overlap check finds no new active dispatch on a dispatch-1 file.
- The lead records `agent-ops decisions sprawl-grant` for `new-module:agent_ops.guards`, `new-module:agent_ops.dispatch_cleanup` and their edges.
- For dispatch 2 only: `d-20261218-1538-9e49` has merged.
- Covering agy, Codex or Grok needs the host harness result first. Without it Guard 1 ships for Claude only.

## Sprawl scope

The implementation adds two modules to `agent-practice-sprawl.toml`: `agent_ops.guards` and `agent_ops.dispatch_cleanup`, plus their test modules. They add edges from `hook`, `handoffs`, `cli` and `garden` to the new modules, and from the new modules to the existing ones listed above. These are expert-recommended new modules and internal edges inside the agent-practice division's remit, so the lead approves them with `agent-ops decisions sprawl-grant` (b-20261215-0019-6c56). No budget of an existing module is raised. If a call site would push an over-budget module further, the worker files a decision brief instead of moving logic into it.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation plan budget is two new modules, no service, no wire format, no new layer, and about 1,050 lines: 120 question guard, 160 ready-ack guard, 40 events and config, 170 dispatch cleanup, 40 call sites and prompt text, and 520 tests. The event lines reuse the existing `events.jsonl` record shape.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Design only; the two modules are budgeted for implementation in the prose above. |
| New external services or daemons | 0 | 0 | 0 | Guards run in the existing hook and CLI. |
| New protocols or wire formats | 0 | 0 | 0 | Events reuse the `events.jsonl` line shape; hold evidence reuses `Hold.detail`. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Guards are plain functions. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

not needed: the guards read Agent Ops' own stores and run git and Herdr through the existing runners. A policy engine such as OPA would add a daemon and a rule language for four checks.

## Out of scope

- Turning on enforce mode for the approval authority table (`authority.qualify_refusal`). Guard 1 checks owner tier itself and leaves the table's phase 1 alone.
- Changing who may answer decisions, or the decision queue.
- Bulk `agent-ops cleanup` and its force-prune path.
- Guarding plain-text owner questions in chat. A hook cannot see them. The garden's existing transcript audit is the place for that.
