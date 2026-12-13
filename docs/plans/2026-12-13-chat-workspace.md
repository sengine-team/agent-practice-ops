---
kind: plan
status: draft
date: 2026-12-13
last_verified: 2026-12-13
level: I1
---

# Shared chat workspace with subject-keyed tabs

Give the owner one Herdr workspace, `chat`, where each ad hoc conversation gets its own tab keyed by a subject, so those chats stop landing on the busy `oversee` and `<short>:ovr` desks.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-13
- **Read when:** building `agent-ops chat`, changing interactive tabs, deciding where an owner conversation should run, or changing the sidebar order around interactive workspaces.
- **Search terms:** chat workspace, subject-keyed tabs, interactive tabs, int tabs, owner chat, ad hoc conversation, idle reap protection, sidebar layout, interactive-sessions.json, chat-subjects.json.
- **Relates to:** [interactive tabs](../../plugin/scripts/agent_ops/interactive.py), [sidebar order](../../plugin/scripts/agent_ops/layout_order.py) and [standing divisions ADR](../adr/0004-general-staff-divisions-and-standing-oversee.md).

## Goal

The owner wants to chat about a subject without interrupting a desk that is routing work. Today that is not possible, for four reasons recorded in brief b-20261213-2206-3ee9:

- `agent-ops dispatch REPO TASK --interactive` needs a repo, and the repo's division decides where the tab opens.
- The tab opens inside the leader's own `<short>:ovr` workspace, next to the busy leader.
- From the oversee desk, `dispatch_worker.dispatch_division` sends only non-interactive investigate and review work to `oversee:ao`. General Staff cannot host an interactive tab. The `oversee-int-` label is recognized, but nothing creates it.
- `agent-ops message` defaults to `--delivery idle-only`, so a message to a busy desk waits until that desk is idle.

This plan adds an `agent-ops chat SUBJECT` command. It opens or reuses the tab `chat-int-<subject>` in a single `chat` workspace. A subject may name no repo, one repo or several, and it does not need a division. The owner approved planning in handoff h-20261213-2206-7ed3. This document is the plan only; no product code is in this change.

## Architecture

A new module, `agent_ops.chat`, owns subjects: their names, the repos and division each one is bound to, and whether a live tab already exists. It launches through the existing dispatch path with `interactive=True`, an explicit division and a new workspace override. So host choice, quota selection, folder trust, launch checks and the first prompt all stay in `agent_ops.dispatch` and `agent_ops.interactive`. Chat tabs are recorded in the existing `interactive-sessions.json`, so the interactive sweep closes exited chat tabs by the same rule as `int:` tabs. The idle worker sweep and relabel never visit the `chat` workspace, so they need no change.

## Tech Stack

Python, tested with the existing pytest harness and fake Herdr runners. One new JSON state file goes in the Agent Ops state directory, under the existing file lock. Agent Practice Sprawl budgets apply.

## Global Constraints

- Build a working proof of concept first. Add no new gates.
- Do not edit `layout_order.py` or `layout.py` while the auto-layout work on branch `dispatch/d-20261213-2149-bcda` is unmerged.
- Never move, relabel or close a pane, tab or workspace that `agent-ops chat` did not create.
- Never steal focus unless the owner passes `--focus`.
- Never launch a chat on a remote offload host. Interactive dispatch already refuses this.

## Where the chat workspace sits in the sidebar

The `chat` workspace needs no layout code, because both today's order and the owner's new order already put an unrecognized label where the owner wants interactive workspaces.

The owner's order, from brief b-20261213-2149-9865 and its amendment b-20261213-2153-13c4, is:

1. `oversee`
2. `oversee:ao`
3. Interactive workspaces that Agent Ops does not otherwise manage, in their current relative order.
4. Each `<short>:ovr`, followed by its `<short>:ao`.

On master, `layout_order.compute_order` puts any label it does not recognize into its `interactive` list. The label `chat` matches none of its other tests: it is not `oversee`, `oversee-runs` or `oversee:ao`, it has no `:ovr` or `:ao` suffix, no `ovr:`, `agent-ops:` or `agent-runs:` prefix, and it is not `~`. Today that list comes after the division desks and home. The amendment moves it to position 3, which is exactly where `chat` should sit.

The auto-layout branch could not be read for this plan. It lives on the offload host legion at `/mnt/data/offload/dispatch-d-20261213-2149-bcda`, commit 94f8679, and there was no SSH master from omarchy-main to legion. Opening one needs the owner's key touch. The design relies on that worker's own briefs instead:

- b-20261213-2202-fb52: `layout.py` gains `auto_layout` and `settle_layout`, `layout_order.py` gains a stable worker order, and `cli.main` gains a one-line hook.
- b-20261213-2203-4cdc: practice:ovr held the budget grant because the proof put the unmanaged workspace `scratch` last. The worker is rebuilding with the amendment.

Two checks wait until that branch merges:

- Add one `compute_order` test that places `chat` between `oversee:ao` and the first `<short>:ovr`.
- Confirm the auto pass runs after `agent-ops chat` creates the workspace. If the hook in `cli.main` runs after every command, that is already true. If it runs only after named commands, add `chat` to that list, about one line.

Whether `chat` should be pinned first within the interactive block, ahead of other unmanaged workspaces such as `scratch`, is open question Q2.

## Subjects are keyed apart from repos and divisions

A subject is a normalized slug, chosen by the owner, that names a conversation. It is not a repo and not a division. The owner can reopen it days later and keep going.

### How a subject is named and stored

`agent-ops chat SUBJECT` normalizes `SUBJECT` with the existing `interactive.normalize_slug`, so it uses only `[a-z0-9_-]`. The raw text is kept as the subject's title.

Each subject is a row in a new file, `chat-subjects.json`, in the Agent Ops state directory, written under the same file lock pattern as `interactive-sessions.json`. A row holds:

- `subject` and `title`.
- `repos`: zero or more repo paths, from repeated `--repo` flags.
- `division`: the bound division, or empty.
- `created` and `last_opened`.
- `pane_id` of the most recent tab.
- `agent`: the Herdr agent name of the most recent tab, so other agents can message it.
- `handoff_path`: `prompts/handoff-chat-<subject>.md`. The `handoff-chat-` stem cannot collide with an `int:` tab's `handoff-int-<slug>.md`.

The file is local state like the other Agent Ops state files. It is not a protocol another program reads.

### How a subject gets a division, if any

A subject binds to a division only when that is unambiguous:

1. `--division D` binds it to `D`.
2. Otherwise, if every `--repo` belongs to the same division, it binds to that division.
3. Otherwise it stays unbound. This covers no repos, and repos owned by more than one division.

A binding does not lock anything. It decides only two things: the default division for `agent-ops brief add` from inside the chat, and which division owns the worktree in build mode. Two subjects may bind to the same division, and one subject may name repos from several divisions.

### Where a chat runs

The working folder depends on the subject:

- **One repo:** the repo itself in investigate or review mode, or a dispatch worktree of it in build mode, exactly as `--interactive` does today.
- **No repo, or several:** one shared folder, `~/.local/state/agent-ops/chat/`. One shared folder means folder trust is granted once for all such chats. A folder per subject would ask for trust each time.

Build mode needs exactly one repo, because the worktree, the gate and the deterministic integration all belong to one repo's division. With no repo or several repos, `agent-ops chat` refuses `--mode build` and says to name one repo.

### Opening and reopening

`agent-ops chat SUBJECT` works in five steps:

1. Load the subject row under the lock, creating it if it is new.
2. Ask Herdr for its agent list. If Herdr cannot answer, refuse and say why, rather than risk a second agent on the same subject.
3. If `herdr agent list` shows a live agent on the row's `pane_id`, print the tab label, agent name and pane. Focus it only with `--focus`. Do not launch a second agent. A pane that is still listed but whose agent has exited or stopped does not count as live.
4. Otherwise, if the handoff file is not empty, move it to `prompts/archive/` with a timestamp. Then launch through `dispatch_launch.run` and tell the new agent, in its task text, to read the archived copy first. Archiving at launch means the file is empty again, so garden and `chat list` stop reporting work that a new agent has taken over.
5. Store the new `pane_id`, `agent` and `last_opened`.

`agent-ops chat list` prints each subject with its title, repos, division, agent name, whether its agent is live and whether its handoff file holds unfinished work.

### What the launch call passes

The chat module builds a `DispatchOptions` and calls the existing launch. It sets these fields:

- `repo`: the one repo, or the shared chat folder. The chat module creates that folder before `resolve_repo` runs, because `resolve_repo` refuses a missing directory.
- `interactive=True`, and `mode`: `investigate` by default.
- `name=<subject>`. Without it, `_interactive_spec` falls back to the repo's folder name, and every no-repo chat would become `chat-int-chat`.
- `division`: the bound division, or `oversee` when unbound. An explicit division skips `dispatch_division`, so the oversee desk's refusal to host interactive work does not apply. No change to `dispatch_division` is needed.
- Two new fields: `workspace="chat"`, and `extra_env=(("AGENT_OPS_CHAT_SUBJECT", <subject>),)`.

`_interactive_spec` copies both into two new `InteractiveSpec` fields, `workspace` and `extra_env`. `open_interactive_pane` already builds the tab's environment from the spec, so it appends `extra_env` there. `dispatch_context.open_pane` and the relaunch in `dispatch_scope.start_and_brief` receive only the spec, so they need no change. That is about 4 lines in `agent_ops.dispatch`.

### The first chat creates the workspace

Today `open_interactive_pane` looks for its workspace with fallbacks: `find_workspace_id(herdr, ws_lbl, f"{tag}:ovr", f"ovr:{tag}")`. When `chat` does not exist yet, a bound chat would match its division's `<short>:ovr` and open on the busy desk. When `InteractiveSpec.workspace` is set, the call must drop both fallbacks, so a missing `chat` is created instead. This is true for the first chat, and again after the owner closes the last one.

## Chat tabs are protected from idle cleanup

Chat tabs are safe from idle cleanup mostly because the code that closes idle panes never visits the `chat` workspace. Recording them in `interactive-sessions.json` and teaching `is_interactive_label` the new prefix covers the one path that does.

### Which cleanup paths reach a chat tab

- **The clean sweep never visits it.** `clean_sweep.evaluate_pane` returns early for any pane outside a worker workspace, and `chat` is not one: `is_worker_workspace` matches only `ao`, a `:ao` suffix and the `agent-ops:` and `agent-runs:` prefixes. Idle worker reaping therefore never sees a chat pane.
- **Relabel never visits it.** `relabel_plan.plan_relabel` plans changes only for oversee and worker workspaces, so a chat tab keeps the label it was created with.
- **Oversee pane pruning never visits it.** `herdr_panes.prune_stale_oversee_panes` works inside one oversee workspace only.
- **The interactive sweep does visit it.** `sweep_interactive_tabs`, run during `oversee --rotate` and `agent-ops clean`, reads every row of `interactive-sessions.json`. `interactive_store.is_protected_pane` keeps any tab whose recorded or live label fails `is_interactive_label`. So without the new prefix a chat tab is kept forever, even after its agent exits. With the prefix, a chat tab follows the `int:` rule: closed only when its agent has exited or stopped and the tab is not focused. The subject row survives, so reopening the subject starts a new tab.
- **No timed reaping.** `InteractiveSession.nudged_at` is stored but nothing sets it, so `int:` tabs are never closed for being idle. Chat tabs keep that behavior. The owner closes a chat by ending the agent.
- **Desk sleep.** The idle-desk sleep work from brief b-20261213-2149-9865 targets `<short>:ovr` leaders. `chat` is not a leader workspace, so it should be untouched. Add a test once that work lands.

### Two predicates must both learn the prefix

`is_interactive_label` exists twice, in `interactive_labels.py` and in `division_identity.py`. The two are identical today. Only the first decides the interactive sweep. Add `chat-int-` to both anyway, so `interactive_slug_from_label` and later callers agree. Add a test that runs the same labels through both copies, so they cannot drift. Merging them is out of scope, because `agent_ops.interactive` may import only `agent_ops.tools`.

### One slug must not erase another

`interactive_store.record_session` drops every existing row with the same slug, from any workspace. A chat subject `docs` would erase the record of an unrelated `practice:ovr-int-docs` tab, and that tab would lose its pane-ID protection. Change the duplicate test from the slug to the tab label, which includes the workspace. Same-pane replacement stays as it is.

## How results get back from a chat

The owner sits in the chat, so answers stay in the pane. Only work meant for a lead leaves it, and it leaves as a brief or a handoff, which do not interrupt a busy desk.

- **Answers and questions** stay in the tab. The existing interactive prompt already tells the agent to ask with the multiple-choice question tool and `herdr notification show --sound request`.
- **A decision or finding for a lead** goes out with `agent-ops brief add --division D`. `D` is the bound division, otherwise the division that owns the repo the finding is about, otherwise `oversee`. Briefs are pulled from a queue, so they reach a busy desk without interrupting it.
- **Work for a lead** goes out with `agent-ops handoff add --division D`. Handoff delivery queues an inbox wake, which reaches the lead only when it is idle.
- **Build-mode results** file the usual manual `info` gate brief, so deterministic integration works as it does for any dispatch.
- **No automatic stop brief.** `stop_defer.on_stop` files one notice for each dispatch that ends a turn without a result. For an attended chat, that notice is noise in the division's queue, or in General Staff's queue when the chat is unbound. Return early from `on_stop` when `AGENT_OPS_CHAT_SUBJECT` is set. The check must sit there, before the hold. A notice held while background work runs is filed later by `stop_held.recheck`. That call uses a stored environment with only the dispatch ID, division and repo, so a check inside `briefs.auto_brief_on_stop` would miss it.
- **Unfinished work** goes to the subject's handoff file. `interactive.scan_unfinished_handoffs` globs `handoff-int-*.md` today. Extend it to `handoff-chat-*.md` too, so garden reports unfinished chats. Reopening the subject archives the file and hands the copy to the new agent.
- **Messages into a chat** from a lead or from oversee name the chat's agent or pane, as `chat list` prints them: `agent-ops message <agent>`. The Herdr path in `message_idle` matches only an agent name or a pane ID, not a tab label, and a chat agent is named `ao-<stem>-<hex>` like any dispatch. The idle-only default is right here, because the owner may be typing.

To make that routing possible, `InteractiveSpec` gains a `workspace` field, besides the `extra_env` field above. When it is set, four things follow from it: the workspace label, the tab label `<workspace>-int-<slug>`, the handoff path `handoff-<workspace>-<slug>.md`, and no `:ovr` fallbacks when looking up the workspace. The chat module puts the routing rules above in the task text.

Phase 2 adds `agent-ops chat SUBJECT --from-brief BRIEF`, which seeds a new chat with a brief's title and summary. A lead or oversee can then move an owner's ad hoc thread off its desk with one command, and does not have to keep answering on the desk. The oversee skill gains one line telling oversee to offer `agent-ops chat <subject>` when the owner starts a conversation unrelated to the queue.

## Build order

The work comes in three phases, each a working step that can be integrated alone.

1. **Investigate and review chats.**
   - Add the `agent_ops.chat` module with `chat SUBJECT` and `chat list`.
   - Add the `workspace` and `extra_env` fields to both `InteractiveSpec` and `DispatchOptions`.
   - Add the `chat-int-` prefix to both label predicates, and the `handoff-chat-` glob to the garden scan.
   - Change the duplicate test in `record_session`.
   - Return early from `stop_defer.on_stop` for chat sessions.
   - Test with the fake Herdr runners already used in `test_interactive.py`. Besides the success paths, cover these cases:
     - `--mode build` with no repo or several repos is refused.
     - Reopening when the pane is still listed but its agent has exited launches a new agent.
     - Reopening when Herdr cannot list agents refuses and launches nothing.
     - With no `chat` workspace and an existing `<short>:ovr`, a bound chat creates `chat` and does not open on the desk.
     - A chat subject with the same slug as an existing `<short>:ovr-int-<slug>` record leaves both records in place.
     - A chat's end of turn files no notice, both directly and after a hold for background work.
     - `sweep_interactive_tabs` closes an exited, unfocused chat tab and keeps a live one.
   - Prove the flow on a disposable Herdr server, as the layout worker did: open, reopen, end the agent, run `agent-ops clean`, and check that focus did not move.
2. **Build chats and moving a thread off a desk.** Allow `--mode build` with one repo. Add `--from-brief` and the oversee skill line.
3. **Layout checks, after the auto-layout branch merges.** Add the `compute_order` test for `chat`. Confirm the auto pass runs after `chat`. Pin `chat` first in the interactive block if the answer to Q2 is yes.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 1 | 0 | `agent_ops.chat` holds subjects so the modules at their limits stay small. |
| New external services or daemons | 0 | 0 | 0 | |
| New protocols or wire formats | 0 | 0 | 0 | `chat-subjects.json` is local state that only `agent_ops.chat` reads. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines in `agent_ops.chat` | 420 | 365 | 0 | About 165 source lines and 200 test lines; the budget is that plus 15%. |
| New lines in existing modules | 60 | 49 | 0 | About 21 source lines and 28 test lines across five modules, as the Sprawl budget section shows. |

## Library search

Not needed: the work stores a small JSON list under the existing file lock, normalizes slugs with the existing `normalize_slug`, and launches agents through the existing dispatch path. No new runtime library is needed.

## Sprawl budget

The new module, `agent_ops.chat`, is `chat.py`, `chat_cli.py` and `plugin/tests/test_chat.py`. It may import `agent_ops.dispatch`, `agent_ops.interactive`, `agent_ops.divisions` and `agent_ops.tools`. Its one consumer is `agent_ops.cli`. Its budget is 420 lines.

Every existing module this touches is at or near its budget. These sizes were measured on 2026-12-13 with `agent-practice-sprawl measure` at commit 6327c24.

| Module | Current / limit | Added lines | Fit |
| --- | --- | --- | --- |
| `agent_ops.interactive` | 543 / 550 | about 12 source and 20 test | Needs a raise to 580 |
| `agent_ops.division_identity` | 111 / 112 | 1 | Fits, at the limit |
| `agent_ops.dispatch` | 659 / 659 | about 4 | Needs a raise to 665 |
| `agent_ops.stop_defer` | 509 / 586 | about 1 source and 8 test | Fits |
| `agent_ops.cli` | 1570 / 1570 | about 3 | Needs a raise to 1575 |
| `agent_ops.oversee`, which holds the layout files | 1061 / 1061 | 0, or about 3 if Q2 pins `chat` | Phase 3 only, after the auto-layout raise |
| `agent_ops.clean`, `agent_ops.garden`, `agent_ops.message`, `agent_ops.divisions` | at or near their limits | 0 | No change |

The three raises, for `agent_ops.interactive`, `agent_ops.dispatch` and `agent_ops.cli`, fall under the Sprawl delegation that owner brief b-20261213-2136-2d1b extended to module budget raises, built in commit a691642. practice:ovr can grant them. Each will go to the lead as a decision brief with exact scope lines when the build starts.

The new module is different: only the owner can approve it. `sprawl_scopes` refuses any delegated grant that names a module not yet in `agent-practice-sprawl.toml`, with the reason "new modules and third-party dependencies stay with the owner". So the `agent_ops.chat` entry, its 420-line budget and its edge from `agent_ops.cli` need an owner decision before the build starts. That is Q6.

Putting the code in an existing module instead does not work. `agent_ops.interactive` may import only `agent_ops.tools`, and the chat code must call the dispatch launch, which already imports `agent_ops.interactive`. That would be an import cycle. `agent_ops.dispatch` could hold it, but its charter is launching workers, not keeping subjects, and it would need a raise of about 365 lines.

## Open questions for the lead and the owner

- **Q1:** Is `chat` the right workspace name? The owner sees it in the sidebar. `oversee-int` would need no predicate change, but it reads as part of General Staff, which is what the owner wants to avoid.
- **Q2:** Should `chat` be pinned first among the interactive workspaces, or keep its relative order like any unmanaged workspace? The amendment says "in current relative order", but `chat` is managed by Agent Ops.
- **Q3:** Should a chat the owner opens take focus by default? This plan keeps `--no-focus`, like interactive tabs, and adds `--focus`. The owner usually starts a chat to use it right away.
- **Q4:** Should the automatic stop brief be skipped for every chat, as planned, or only for unbound ones? A bound chat's stop notice tells its lead that an owner conversation touched the repo.
- **Q5:** The dispatch prompt names branch `dispatch/d-20261213-2149-bcda`. That branch exists only on legion, and it could not be read. Should the lead confirm its order rule once it merges, or ask the owner for a key touch so the next build worker can read it first?
- **Q6, for the owner:** May `agent_ops.chat` be added as a new module with a 420-line budget, importing `agent_ops.dispatch`, `agent_ops.interactive`, `agent_ops.divisions` and `agent_ops.tools`, with `agent_ops.cli` as its consumer? A lead cannot grant a new module.
