---
kind: plan
status: draft
date: 2026-12-14
last_verified: 2026-12-14
level: I1
---

# Survey and remediation plan for Agent Ops, Quota, and Herdr wrapper CLI gaps

Eliminate the state-file inspection, manual JSON editing, raw SSH, and raw `herdr agent prompt` workarounds that standing desks and workers currently fall back to across `agent-ops`, `agent-quota`, `agent-practice-quota-select`, and the Herdr wrapper CLIs.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-14
- **Read when:** prioritizing CLI follow-ups from handoff `h-20261214-2338-da9b`, initializing the ready `agent-practice-ops` CLI remediation run, coordinating companion CLI changes in `agent-quota`, `agent-practice-quota-select`, or `herdr`, or drafting owner-tier decision briefs for `oversee`.
- **Search terms:** CLI gaps survey, h-20261214-2338-da9b, handoff show, brief show, oversee --rotate --handoff-pane, handoff deliver, agent-ops message --machine, Legion workers, provider hold, agent-quota exclude, agent-quota override, herdr notification show, pane.close_if, handoff-ack-refused, PurePosixPath.full_match, offload read, offload agents, offload quota, dispatch reconcile.
- **Relates to:** [agent-ops message](../features/agent-ops-message.md), [leader rotation](../features/leader-rotation.md), [standing handoffs](../features/standing-handoffs.md), [decision routing](../features/decision-routing.md), [offload dispatch](../features/offload-dispatch.md), [desk sleep](../features/desk-sleep.md), [receipt-based clean](../features/receipt-based-clean.md), and [pane reaping plan](2026-12-14-pane-reaping-and-held-surfacing.md).

## Goal

Owner order `h-20261214-2338-da9b` (adding to `h-20261214-2333-9639`) asks Agent Practice to survey `agent-ops`, `agent-quota`, `agent-practice-quota-select`, and the Herdr wrapper CLIs for gaps that force operations agents to inspect or edit state files, run raw `herdr agent prompt` (including over SSH to Legion), or invent shell workarounds.

This plan records the evidence-backed survey from live state logs (`~/.local/state/agent-ops/events.jsonl`, `adhoc/*.jsonl`, `garden/latest.md`, `garden/escalate-agent-practice.md`, briefs, and handoffs) and source inspections across all four CLI codebases, ranks 18 concrete gaps with exact fixes, separates in-progress work and owner-tier / cross-division items, and provides an executable `## Units` table for the `agent-practice-ops` items that `practice:ovr` can dispatch under its standing remit.

## Architecture

Keep every `agent-practice-ops` CLI addition inside existing module boundaries, reusing existing storage, locking, and Herdr/SSH runners rather than creating parallel state readers:

- **Single-record & filtered inspection (`agent_ops.handoffs`, `agent_ops.divisions`, `agent_ops.list_views`, `agent_ops.decisions`, `agent_ops.sprawl_approvals`, `agent_ops.oversee`, `agent_ops.message`):** Expose read-only `show` / `list` views over existing JSON stores (`briefs/*.json`, `handoffs/*.json` + `handoffs/inbox/*.json`, `decisions.json`, `sprawl-approvals.json`, `dispatches/*.json` + `dispatch-worktrees.json`, `messages/*.json`) with `--json` and full untruncated single-ID rendering so agents never shell out to `python3 -c` / `jq` on `~/.local/state/agent-ops/`.
- **Delivery, rotation, and refusal observability (`agent_ops.leader_lifecycle`, `agent_ops.oversee`, `agent_ops.handoffs`, `agent_ops.message_pointer`, `agent_ops.decisions`, `agent_ops.desks`):** Return structured reasons instead of silent empty output or generic refusal text on `oversee --rotate --handoff-pane`, `handoff deliver`, `handoff ack`, `decisions verify`/`local`, `desks`, and `dispatch_stale` verification.
- **Remote offload messaging & inspection (`agent_ops.message`, `agent_ops.offload`):** Surface explicit `--machine` targeting and `machine:pane` syntax on `agent-ops message`, and wrap common remote Legion/Basement inspections (`offload agents`, `offload read`, `offload quota`) over existing `herdr --machine` and `peer-ssh` paths.
- **Provider holds & quota parity (`agent_ops.quota_select`, `agent_ops.dispatch`, `agent-quota`, `agent-practice-quota-select`):** Enforce persistent provider exclusions and per-role overrides so a desk pin or a provider hold (such as the Grok hold `b-20261214-1105-bc8f`) cannot silently bleed into unrelated worker dispatches.
- **Herdr CLI & wrapper consistency (`agent_ops.interactive`, `herdr`, `herdr-layout`, `herdr-ssh-keeper`, `notification-agent-session`):** Reorder `herdr notification show` arguments defensively in `agent-ops` while `herdr` fixes its option parser, track server-side guarded `pane.close_if` as a `herdr`/owner dependency, and standardize `--json`/`--dry-run` on local Herdr wrapper scripts.

## Tech Stack

Python (`>=3.13` for `agent-practice-ops`, `agent-quota`, and `agent-practice-quota-select`), Rust (`herdr`), Bash (`herdr-layout`, `herdr-desktop-pane`, `peer-ssh`, `notification-agent-session`), TOML, pytest, Herdr socket API, `peer-ssh`, Agent Practice Docs, and Agent Practice Sprawl.

## Global Constraints

- **Respect active sibling dispatches:** Do not duplicate or collide with in-progress branches `dispatch/d-20261214-2337-f6e8` (desk/chat model picker on `oversee` and `chat`) and `dispatch/d-20261214-2337-b799` (chat-to-oversee escalation route). Rebase any overlapping `oversee`/`chat` CLI work after those land.
- **Respect active live holds (`b-20261214-1333-ef9c`, `b-20261214-1105-bc8f`):** `agent-quota` live install, Herdr inbox server cutover, and Grok worker dispatches remain held. Test every CLI change in a disposable state directory / isolated install prefix before requesting live activation.
- **Preserve Sprawl caps and module budgets:** Several target modules (`agent_ops.leader_lifecycle`, `agent_ops.oversee`, `agent_ops.handoffs`, `agent_ops.dispatch`, `agent_ops.message`) sit at or near their `budget_lines` caps. Measure post-merge sizes and record any needed lead/owner Sprawl grants before ticking implementation units.
- **No silent downgrades or raw PTY bypasses:** Remote messaging must continue to honor idle-composer / focus guards and write durable receipts; `oversee` must never receive WalkyTalky or raw PTY prompts.
- **Runtime interpreter safety:** Installed hooks and CLI entrypoints must invoke a Python `>=3.13` interpreter (or avoid 3.13-only APIs in hook paths) so worker virtualenvs with Python 3.12 on `PATH` cannot crash pre/post-tool hooks.

## Survey Evidence Summary

Mined on 2026-12-14 against `agent-practice-ops` commit `580a033`, `agent-quota` `c1d55a4`, `agent-practice-quota-select` `e5aab17`, `herdr` installed `0.9.5-local.workspace-10.1` (source `/mnt/work/projects/herdr`), and live operational state under `~/.local/state/agent-ops/`:

| Evidence source | Window / Scope | Key quantitative signals |
| --- | --- | --- |
| `~/.local/state/agent-ops/adhoc/*.jsonl` | 7,492 entries scanned; Dec 12–14 operational window | **915** state-file adhoc hits (**713** direct JSON reads of `briefs/` [301], `handoffs/` [116], `dispatch-worktrees.json` & `dispatches/` [64], `runs/` [35], `decisions.json` [24], `sprawl-approvals.json` [16], `oversee-sessions.json` [9], `messages/` [5], `paused-divisions.json`/`merge-holds.json` [6]); **151** raw `ssh`/`peer-ssh` calls to Legion/Basement (`herdr agent read` [23], `agent-quota` [18], `git` [16], `herdr agent list` [11], `herdr pane close`/`agent stop` [2], `herdr agent prompt`/`send-keys` [2+], `agent-ops` [117]); direct edits to `config.toml`, `sprawl-approvals.json`, and `host.toml`. |
| `~/.local/state/agent-ops/events.jsonl` | 10,728 total events; last 72h breakdown | **387** `hook-error` (`AttributeError: 'PurePosixPath' object has no attribute 'full_match'`); **45** `tick-spawn-failed` (last 72h; 234 total); **15** `desk-sleep-skipped` (`no handoff note`); **15** `authority-would-refuse`; **8** `handoff-ack-refused` (all on Dec 14 across `series-engine`, `local-generation-services`, `omarchy`). |
| `~/.local/state/agent-ops/garden/latest.md` & `escalate-agent-practice.md` | 2026-12-14 24h & 2h digests | `hook-error x387`, `handoff-ack-refused x8`, `comms: stale pointer >30m` x3, `comms: unacked inbox >2h` x28+ queues, `herdr: agy panes missing agent_session x4`, 181 refused worktrees in cleanup dry-run. |
| Briefs & Handoffs (`Dec 12–14`) | `b-20261214-*`, `b-20261213-*`, `h-20261214-2338-da9b` | `b-20261214-1801-8055` (desk model gap), `b-20261214-2252-b687` (chat `handoff add` + `herdr notification show`), `b-20261214-2335-013a` (Grok hold violated by auto-dispatch), `b-20261214-0016-094d` (`decisions` generic refusals & `0.75s` timeout), `b-20261214-1400-409b` / `b-20261214-1609-4eea` (stale dispatch evidence deadlock), `b-20261214-1441-fa03` (Herdr guarded close), `b-20261214-1452-82cb` (Legion `l-legion:wV:p2` stale message), `b-20261213-1654-7675` (`handoff deliver` silent hold). |

## Ranked CLI Gaps

Status legend:
- **in-progress:** active sibling dispatch already implementing the fix.
- **ready:** inside `practice:ovr` standing remit; ready for a ticked run (subject to normal Sprawl/budget checks).
- **handed-off:** owned by another division (`herdr`) or tracked in an upstream repo.
- **owner-tier:** requires owner decision brief to `oversee` (live install hold, server cutover, or cross-division policy contract).

| Rank | Priority | CLI / Repo | Gap | Status | Routing |
| ---: | --- | --- | --- | --- | --- |
| 1 | P0 | `agent-ops` (`oversee`, `chat`) | No explicit `--model`/`--effort` option or persistent per-desk/default model config | in-progress | Sibling `d-20261214-2337-f6e8` |
| 2 | P0 | `agent-ops` (`chat`, `handoff`) | Chat sessions cannot send handoffs/orders to `oversee` | in-progress | Sibling `d-20261214-2337-b799` |
| 3 | P0 | `agent-ops`, `agent-quota`, `quota-select` | No persistent provider hold/exclude CLI; `dispatch` auto-select violates Grok hold; `override` lacks `--task`/`--effort` | ready + owner-tier | Local `agent-ops` guard ready; `agent-quota` live install owner-tier |
| 4 | P0 | `herdr` + `agent-ops` (`interactive`) | `herdr notification show` rejects `--sound`/`--body` before `<title>`, contradicting `--help` and `interactive.py` | ready + handed-off | Defensive order fix ready in `agent-ops`; parser fix handed off to `herdr` |
| 5 | P1 | `agent-ops` (`brief`, `handoff`, `decisions`, `dispatch`, `message`) | Missing single-record `show` and filtered `list` commands (713 direct state-JSON reads since Dec 12) | ready | Ticked run (`cli-inspect-*` units) |
| 6 | P1 | `agent-ops` (`message`) | No `--machine` flag or `machine:pane` syntax for Legion/remote workers; forces raw `ssh ... herdr agent prompt` | ready | Ticked run (`message-remote` unit) |
| 7 | P1 | `agent-ops` (`oversee`) | `oversee --rotate --handoff-pane` prints nothing and leaves no receipt when skipped/timed out/unmatched | ready | Ticked run (`rotate-receipt` unit) |
| 8 | P1 | `agent-ops` (`handoff deliver`) | `handoff deliver` does not explain why a queued handoff for an idle desk stays queued or held | ready | Ticked run (`handoff-deliver-explain` unit) |
| 9 | P1 | `agent-ops` (`offload`) | No remote inspection subcommands (`offload agents`, `offload read`, `offload quota`); forces 151 raw `ssh` calls | ready | Ticked run (`offload-inspect` unit) |
| 10 | P1 | `agent-ops` (`hooks`) | Hook runner invokes bare `python3`, hitting `PurePosixPath.full_match` `AttributeError` (387x in 72h) under Python 3.12 venvs | ready | Ticked run (`hook-python-compat` unit) |
| 11 | P2 | `agent-ops` (`decisions`) | `decisions verify` / `local` print opaque refusals; `herdr workspace list` uses fragile `0.75s` timeout; empty offload store misleads | ready | Ticked run (`decisions-diagnostics` unit) |
| 12 | P2 | `agent-ops` (`handoff ack`) | `handoff ack` refuses with generic text and omits caller/expected identity in stderr and `handoff-ack-refused` events (8x in 72h) | ready | Ticked run (`handoff-ack-diag` unit) |
| 13 | P2 | `agent-ops` (`desks`) | `agent-ops desks` lacks `--json`, session age, model, paused status, and handoff-note readiness (15x `desk-sleep-skipped`) | ready | Ticked run (`desks-inspect` unit) |
| 14 | P2 | `agent-ops` (`dispatch`) | Stale-dispatch overlap deadlock (`dispatch_stale.py`) has no diagnostic breakdown or lead reconcile command | ready | Ticked run (`dispatch-reconcile` unit) |
| 15 | P2 | `agent-ops` (`handoff`, `brief`, `garden`) | Ergonomic mismatches: `handoff add` rejects `--division`, `brief add` lacks `--summary-file`, `garden --notify` help/flag drift | ready | Ticked run (`cli-ergonomics` unit) |
| 16 | P2 | `agent-quota`, `quota-select` | `quota-select status` hides scores during override; `agent-quota status` lacks `--json`/`--no-refresh`; `agent-quota pick` flag drift | ready + owner-tier | Branch work ready; `agent-quota` live install owner-tier |
| 17 | P2 | `herdr` + `agent-ops` (`clean`) | No server-side guarded `herdr pane close` (`pane.close_if`); blocks safe unattended pane reaping | handed-off + owner-tier | Cross-division `herdr` dependency + owner cutover |
| 18 | P3 | Herdr wrappers (`herdr-layout`, `herdr-ssh-keeper`, `notification-agent-session`) | Missing `--json`/`--dry-run`/`--session` on wrapper scripts; stale `.backup.*` clutter in `~/.local/bin` | ready (companion) | Companion repo (`herdr-layout`, `machine-configuration-omarchy-main`) |

## Detailed Gap Analysis and Concrete Fixes

### Gap 1 (P0, In Progress): No model/host picker on `agent-ops oversee` and `agent-ops chat`
- **Evidence:** `b-20261214-1801-8055` (`practice:ovr` rotated onto `gemini-4-hydrogen-medium` despite Neon order), `h-20261214-2333-9639`, `h-20261214-2338-da9b`. General Staff had to set a 12h global `agent-quota override set agy --model gemini-4-neon-low` stopgap that also affects worker dispatches.
- **Root cause:** `agent_ops/oversee.py:227-240` and `agent_ops/chat_cli.py` accept `--kind` but neither `--model` nor `--effort`, and `~/.config/agent-ops/config.toml` has no persistent per-desk or default desk/chat model field.
- **Concrete fix (tracked in `d-20261214-2337-f6e8`):** Add `--model` (and `--effort`) to `agent-ops oversee` and `agent-ops chat`; support persistent per-desk (`[divisions.<name>] model = "..."`) and `[defaults]` desk/chat model config honored by `oversee`, `oversee --rotate`, `desks wake`, and `chat`. Verify in an isolated install prefix before live activation, then notify `oversee` so the global `agent-quota` override can be cleared.

### Gap 2 (P0, In Progress): Chat sessions cannot route owner orders to `oversee`
- **Evidence:** `b-20261214-2252-b687`, `b-20261214-2333-40ab` (owner had to copy-paste a chat response to `oversee` because the order never arrived).
- **Root cause:** The chat prompt tells the session to run `agent-ops handoff add --division oversee`, which fails twice: `handoff add` takes `division` positionally (no `--division` flag), and `handoffs_cli.py:42` enforces `divisions.require_orchestrator(os.environ)`, rejecting worker/chat sessions.
- **Concrete fix (tracked in `d-20261214-2337-b799`):** Provide a chat-authorized route to queue and wake `oversee` (narrowly scoped to chat sessions without unlocking general orchestration commands), update the chat prompt template, and add end-to-end tests proving wake delivery.

### Gap 3 (P0, Ready + Owner-Tier): No provider hold / persistent exclusion CLI; `dispatch` violates Grok hold
- **Evidence:** `b-20261214-2335-013a` (`agent-ops dispatch` auto-selected Grok 4.7 for `d-20261214-2335-30d4` despite owner hold `b-20261214-1105-bc8f`; lead had to interrupt the live pane manually and redispatch on Claude). Shared fact `agent-ops-grok-47-override-effort-gap` and `h-20261214-2338-da9b` also document that `agent-quota override set` (`agent_quota/cli.py:199-204`) lacks `--task`/`--role` and `--effort`, causing desk pins to bleed into build workers and dropping explicit reasoning effort.
- **Root cause:** `agent-practice-quota-select pick` only accepts a transient `--exclude` flag; `agent_ops/dispatch_cli.py` and `agent_ops/quota_select.py:82-109` neither expose `--exclude` on `dispatch` nor read a persistent exclusion list; `agent-quota` has only positive `override set` (all tasks, single agent).
- **Concrete fix:**
  1. **Immediate in `agent-practice-ops` (ready):** Add repeatable `--exclude {claude,codex,grok,agy}` to `agent-ops dispatch` and honor `[quota] exclude = [...]` in `~/.config/agent-practice/host.toml` inside `quota_select.pick_via_quota()` and `active_override()`, forwarding `--exclude` to `agent-practice-quota-select pick` and refusing an explicit `--kind` only when `--respect-holds` or emitting a policy warning when overridden.
  2. **In `agent-quota` + `agent-practice-quota-select` (branch ready, live install owner-tier under `b-20261214-1333-ef9c`):** Add `agent-quota exclude set|show|clear <agent> [--hours H | --until ISO] [--reason TEXT] [--json]` persisted in `exclusions.json`, honored by both `agent-quota` and `agent-practice-quota-select` (`pick`, `status`, `doctor`). Add `--task <name>` and `--effort <level>` to `agent-quota override set`.

### Gap 4 (P0, Ready + Handed Off): `herdr notification show` rejects `--sound` / `--body` before `<title>`
- **Evidence:** `b-20261214-2252-b687` (`herdr notification show --sound request --body TEXT "Title"` fails with `unknown option: request` and `unknown option: TEXT`).
- **Root cause:** Clap's specification (`/mnt/work/projects/herdr/src/cli/spec.rs:324`) prints `Usage: herdr notification show [OPTIONS] <TITLE>`, and `agent_ops/interactive.py:131` instructs interactive tabs to run ``herdr notification show --sound request --body "<concise question>" "{lbl}"``. However, `/mnt/work/projects/herdr/src/cli/notification.rs:53` bypasses clap and unconditionally binds `args[0]` as `<title>`, so `--sound` becomes the title and `request` hits `unknown option: request`.
- **Concrete fix:**
  1. **Immediate defensive fix in `agent-practice-ops` (ready):** Update `plugin/scripts/agent_ops/interactive.py:131` (and `plugin/tests/test_interactive.py:92`) to put `"{lbl}"` first: ``herdr notification show "{lbl}" --sound request --body "<concise question>"``. Works on both installed Herdr `0.9.5` and future releases.
  2. **Upstream fix (handed off to `herdr`):** Update `parse_notification_show_args` in `/mnt/work/projects/herdr/src/cli/notification.rs` to parse `--body`, `--position`, and `--sound` in any position relative to `<title>` (matching `spec.rs`) and add unit tests for options-before-title.

### Gap 5 (P1, Ready): Missing single-record `show` and filtered `list` commands across `agent-ops`
- **Evidence:** **713 direct JSON reads** of `~/.local/state/agent-ops/` in `adhoc/*.jsonl` since Dec 12: `briefs/*.json` (301), `handoffs/*.json` + `handoffs/inbox/*.json` (116), `dispatch-worktrees.json` & `dispatches/*.json` (64), `runs/` (35), `decisions.json` (24), `sprawl-approvals.json` (16), `messages/*.json` (5). `h-20261214-2338-da9b` explicitly highlights missing `handoff show`.
- **Root cause:** `brief`, `handoff`, `decisions`, `dispatch`, and `message` expose bounded `list` views (or none at all for `dispatch`, `message`, and `sprawl-grant`), forcing desks to run `python3 -c "import json; ..."` whenever they need the full untruncated record for one brief, handoff, decision, dispatch, Sprawl grant, or message receipt ID.
- **Concrete fix:**
  - `agent-ops handoff show <id> [--json]`: locate `<id>` across both scheduled division queues and `handoffs/inbox/`, printing full title, message, division, repo, timestamps, linked runs, and delivery/ack state (exit 1 if missing).
  - `agent-ops brief show <id> [--json]`: locate `<id>` across all division stores (including resolved/archived) without requiring `--division`, printing full untruncated summary and metadata.
  - `agent-ops decisions show <id> [--json]` and `agent-ops decisions sprawl-grant list [--repo REPO] [--division DIV] [--json]`: inspect one decision row or list recorded Sprawl grants without reading `decisions.json` / `sprawl-approvals.json`.
  - `agent-ops dispatch list [--division DIV] [--repo REPO] [--active] [--machine HOST] [--json]` and `agent-ops dispatch show <id> [--json]`: surface records from `dispatches/*.json` merged with `dispatch-worktrees.json` (complementing `dispatch-queue list`, which only shows queued items).
  - `agent-ops message list [--state STATE] [--division DIV] [--limit N] [--json]` and `agent-ops message show <id> [--json]`, plus documenting `check-stale` explicitly in `agent-ops message --help` (currently hidden as a magic positional string in `message_cli.py:47`).

### Gap 6 (P1, Ready): `agent-ops message` remote/Legion targeting forces raw `ssh ... herdr agent prompt`
- **Evidence:** `h-20261214-2338-da9b`; `b-20261214-1452-82cb` (`message: stale [oversee] m-9b13429de3701a1c — l-legion:wV:p2` escalated 12 times); `adhoc/_global.jsonl` records desks running `ssh omarchy-legion-laptop "herdr agent prompt ao-build-agent-practice-ops-a101 '...'"` and `ssh omarchy-legion-laptop "herdr agent send-keys ..."`.
- **Root cause:**
  1. `message_cli.py:32-44` has no `--machine` flag and `--help` never documents how to address a worker on an offload host.
  2. `message_idle.py:84` and `message_composer.py:61` only parse `machine/target` (slash-delimited), whereas Herdr/briefs frequently name remote panes as `l-legion:wV:p2` (colon-delimited), so `l-legion:wV:p2` fails prefix extraction and falls into `pane could not be resolved`.
  3. When resolution fails, `message_delivery.py:127-129` returns only `"{target} pane could not be resolved; held until it is idle"` without naming which offload machines were queried or whether SSH/Herdr failed.
- **Concrete fix:** Add `--machine <name|herdr_machine>` to `agent-ops message`; accept both `machine/target` and `machine:wX:pY` (when the prefix matches a configured offload `name` or `herdr_machine`) in `message_idle.py` and `message_composer.py`; document remote worker addressing in `agent-ops message --help`; and emit the probed hosts and failure reason (`unreachable` vs `not found`) in the receipt detail and stderr.

### Gap 7 (P1, Ready): `agent-ops oversee --rotate --handoff-pane` prints nothing and gives no receipt
- **Evidence:** `h-20261214-2338-da9b`; verified in `plugin/scripts/agent_ops/rotate.py:169-181, 220-221` and `plugin/scripts/agent_ops/oversee.py:279-281`.
- **Root cause:** `run_handoff_rotation()` returns `[]` silently on three distinct paths: (a) unknown division, (b) `rotation_stop.wait_for_handoff(...)` returns `False` (handoff note missing/stale, pane stayed busy, or wait timed out), and (c) `find_leader(...)` returns `None` inside `_run()`. `_rotate_cmd()` iterates over `lines`, prints nothing, writes no event, and unconditionally returns exit code `0`.
- **Concrete fix:** Return an explicit reason string from every branch of `run_handoff_rotation()` and `_run()` (`unknown division`, `timed out waiting for handoff on <pane>`, `handoff note missing/stale for <pane>`, `leader pane <pane> not found`, `rotated <label> -> <kind> (<new_pane>)`); add `--json` receipt output to `oversee --rotate`; log a `desk-rotate` event in `events.jsonl` on every outcome; exit non-zero on unknown division or failed launch while keeping exit `0` with an explicit status line on benign skip/hold.

### Gap 8 (P1, Ready): `agent-ops handoff deliver` does not explain why a queued handoff for an idle desk stays queued
- **Evidence:** `h-20261214-2338-da9b`, `b-20261213-1654-7675`, `garden/latest.md:239-269` (`comms: stale pointer >30m` x3, `unacked inbox >2h` x28+ queues).
- **Root cause:** `handoffs_deliver.py:139-146` silently filters out pending handoffs that are paused (`h.division in held`), fenced (`not _source_delivery_allowed(h)`), awaiting `--after` dependency, or obsolete — `_cmd_deliver` prints only `Inbox newly queued: 0 notice(s).`. Afterward, `message_cli.py:138` runs `desk_handoffs.notify()` -> `message_pointer.flush()`, where `PointerResult.detail` (e.g., `focused`, `draft in composer`, `not interactive-ready`, `composer could not be read`, `no Herdr agent matched`) is not tied back to the queued handoff IDs for the caller.
- **Concrete fix:** Have `handoffs_deliver.deliver_pending()` collect structured skip reasons for every still-queued handoff (`paused`, `fenced`, `awaiting-dependency:<id>`, `obsolete`, `already-in-inbox-unread`), and have `agent-ops handoff deliver` print both the newly queued notices and a `Still queued / held:` section combining queue skips with `PointerResult` hold details per division/desk (plus `--json` output).

### Gap 9 (P1, Ready): Missing remote offload inspection commands (`offload agents`, `offload read`, `offload quota`)
- **Evidence:** **151 raw `ssh`/`peer-ssh` adhoc commands** since Dec 12 in `adhoc/*.jsonl`: `ssh omarchy-legion-laptop 'herdr agent read ...'` (23), `ssh ... 'agent-quota ...'` (18), `ssh ... 'git status/log ...'` (16), `ssh ... 'herdr agent list'` (11), `ssh ... 'herdr pane close ...'` (2), and `ssh ... 'agent-ops ...'` (117).
- **Root cause:** `agent-ops offload` (`offload_cli.py`) only provides `list`, `status`, `enable`, `disable`, `cleanup`, `return`, and `sync`. Desks monitoring Legion/Basement workers have no supported CLI to list remote workers, read visible terminal output, or inspect remote quota/override state without constructing raw SSH commands.
- **Concrete fix:** Add three read-only subcommands to `agent-ops offload`:
  - `agent-ops offload agents [HOST] [--json]`: query `herdr --machine <herdr_machine> agent list` across enabled offload hosts (or one named host) and join against `dispatches/*.json` to show `host`, `dispatch_id`, `agent`, `pane_id`, `agent_status`, and `repo`.
  - `agent-ops offload read <dispatch-id|agent> [--machine HOST] [--lines N]`: resolve the offload host from `dispatches/*.json` (or `--machine`) and return the last `N` visible lines via `herdr --machine <m> agent read --source visible`.
  - `agent-ops offload quota [HOST] [--json]`: run read-only `peer-ssh <ssh_host> agent-quota override show --json --no-refresh` and `agent-practice-quota-select status --json --no-refresh` (falling back to `agent-quota status`), reporting host quota and active overrides without hand-crafted SSH.

### Gap 10 (P1, Ready): Hook runner invokes bare `python3`, causing 387 `PurePosixPath.full_match` crashes in 72h
- **Evidence:** `events.jsonl` logged **387** `hook-error` events (`AttributeError: 'PurePosixPath' object has no attribute 'full_match'`) in 72h; surfaced at the top of `garden/latest.md:220` (`events: hook-error x387`).
- **Root cause:** `pyproject.toml:5` sets `requires-python = ">=3.13"`, and five modules (`claims.py`, `config_guard.py`, `modules.py`, `landing_scope.py`, `sprawl_repo.py`) call `PurePosixPath.full_match()` (added in Python 3.13). However, `plugin/hooks/hooks.json`, `plugin/hooks/codex/hooks.json`, `plugin/hooks/codex/managed_block.toml`, and `plugin/hooks/grok/agent-ops-gate.json` all invoke bare `python3`, so whenever a worker activates or inherits a Python 3.12 repository `.venv` on `PATH`, every hook event crashes with `AttributeError`.
- **Concrete fix:** Add a small Python `>=3.13` compatibility helper (or resolve a pinned Python `>=3.13` binary in `install.sh` / hook wrapper script, falling back cleanly if `hasattr(PurePosixPath, "full_match")` is false) and add a regression test verifying hook execution when `PATH` puts a Python `<3.13` shim first.

### Gap 11 (P2, Ready): `agent-ops decisions` refusal opacity and fragile `0.75 s` Herdr timeout
- **Evidence:** `b-20261214-0016-094d` (verified in `plugin/scripts/agent_ops/decisions_cli.py:112, 172-183`).
- **Root cause:** `decisions verify` still prints only generic `Cannot verify the current decision source for {key}.` without distinguishing closed brief, non-decision severity, missing pane, or stale dialog revision; `_workspace_refusal` and `_verified_id` hardcode a `0.75 s` Herdr timeout that flakes when the server is busy; and running `decisions list` on an offload host silently returns `[]` (`No open decisions`) even though primary `decisions.json` lives on `omarchy-main`.
- **Concrete fix:** Reuse `decision_briefs.source_refusal(key)` (with exact cause) in `verify` and `local`; raise the Herdr timeout in `decisions_cli.py` from `0.75 s` to `3.0 s`; and warn on stderr when `decisions list`/`scan` runs on a non-primary host where `decisions.json` is absent.

### Gap 12 (P2, Ready): `agent-ops handoff ack` generic refusal and missing diagnostics (`handoff-ack-refused` x8)
- **Evidence:** `events.jsonl` recorded **8 `handoff-ack-refused`** events on Dec 14 (`series-engine`, `local-generation-services`, `omarchy`); flagged in `garden/latest.md:222`.
- **Root cause:** `handoffs_cli.py:98-102` prints only `"Only the receiving agent can acknowledge this handoff."` and logs `handoff-ack-refused` with only `{handoff, queue}`, hiding why `owns_handoff(item.division)` (`handoff_identity.py:12-64`) returned `False` (missing `HERDR_ENV`, wrong `AGENT_OPS_DIVISION`, `agent:<name>` vs `<division>` mismatch, or Herdr lookup timeout).
- **Concrete fix:** Return a structured refusal reason from `handoff_identity.ownership_refusal(division)` naming the caller's resolved division/pane/workspace vs expected `item.division`, include it in stderr and in the `handoff-ack-refused` event payload, and add unit tests for each mismatch path.

### Gap 13 (P2, Ready): `agent-ops desks` lacks session age, model, paused state, and `--json`
- **Evidence:** `events.jsonl` logged **15 `desk-sleep-skipped` (`no handoff note`)** events; `justfile:115` had to add a repo-local `just oversee-sessions` jq recipe reading `oversee-sessions.json`; `adhoc/*.jsonl` shows 10+ direct `python3 -c` reads of `oversee-sessions.json` and `paused-divisions.json`.
- **Root cause:** `agent-ops desks` (`desk_cli.py:90-91`) has no `--json` flag and omits session start age, `nudged_at`, `active_at`, active model, paused flag, and handoff-note readiness.
- **Concrete fix:** Add `--json` to `agent-ops desks` and include pane, host/model, session age, `nudged_at`, `paused`, and `handoff_note` readiness in both text and JSON output (replacing the need to read `oversee-sessions.json` directly); print the exact expected handoff path when `desks sleep` skips a desk for `no handoff note`.

### Gap 14 (P2, Ready): Stale-dispatch verification deadlock has no inspect/reconcile CLI
- **Evidence:** `b-20261214-1400-409b`, `b-20261214-1609-4eea`, `b-20261214-1311-d3df`, `b-20261214-1359-b38f` — historical record `d-20261213-1632-2b39` repeatedly blocked new dispatches with `"Cannot verify dispatch d-20261213-1632-2b39; task or launch evidence is incomplete"`.
- **Root cause:** `dispatch_stale.py:113` collapses all five failure branches (remote active, worktree still exists, branch unmerged, missing agent/machine metadata, live agent probe failed/still present) into one error string, and no CLI exists for a lead to inspect or archive a verified-dead historical dispatch record.
- **Concrete fix:** Emit the exact failing check from `dispatch_stale.stale_or_error()` and add `agent-ops dispatch reconcile <id> [--archive-dead] [--dry-run]` (orchestrator-only) that verifies the pane is absent and worktree is absent/clean/landed before archiving a stale dispatch record out of the active overlap set.

### Gap 15 (P2, Ready): `agent-ops` CLI ergonomic mismatches and stale help text
- **Evidence:**
  - `b-20261214-2252-b687`: `agent-ops handoff add --division oversee ...` fails because `handoff add` uniquely takes `division` positionally while `brief add/list`, `handoff list/deliver`, and `garden` all take `--division`.
  - `garden_report.py:80-85`: `agent-ops garden --notify --help` still claims `"alert oversee via WalkyTalky"`, even though `garden_host.py:132` uses `wake_agent("oversee", ...)` (durable inbox) and ignores the `wake: bool` parameter entirely.
  - Multi-paragraph briefs/handoffs must be shell-escaped on `--summary` / positional `message`, leading to quoting errors in shell commands.
- **Concrete fix:** Support `--division` as an optional alias on `handoff add` (mutually exclusive with positional `division`); fix `garden --notify` help text and remove or wire the dead `--wake` flag; add `--summary-file PATH` (accepting `-` for stdin) to `brief add` and `--message-file PATH` to `handoff add`.

### Gap 16 (P2, Ready + Owner-Tier): `agent-quota` and `agent-practice-quota-select` observability & flag parity
- **Evidence:** Direct inspection of `/mnt/work/projects/agent-quota/agent_quota/cli.py:216-229` and `/mnt/work/projects/agent-practice-quota-select/src/agent_practice_quota_select/cli.py:134-149`.
- **Root cause:**
  1. `agent-practice-quota-select status` skips `score_all()` whenever an override is active (`if override is None:`), hiding live quota percentages whenever General Staff has an override set.
  2. `agent-quota status` has no `--json` and no `--no-refresh`, forcing brittle text parsing.
  3. `agent-quota pick` lacks `--strength`, `--effort`, `--exclude`, and `--no-refresh` (drift from `agent-practice-quota-select pick`).
- **Concrete fix:** Always populate `scores` in `agent-practice-quota-select status` (printing the override banner above the score table, and emitting both `override` and `scores` in `--json`); add `--json` and `--no-refresh` to `agent-quota status` and `--exclude`/`--no-refresh` to `agent-quota pick`. Land on `agent-quota` branch and hold live install behind owner gate `b-20261214-1333-ef9c`.

### Gap 17 (P2, Handed Off + Owner-Tier): Server-side guarded `herdr pane close` (`pane.close_if`)
- **Evidence:** `b-20261214-1441-fa03`, `b-20261214-1442-64a3`, `b-20261213-1128-88c2` (finished `agy` panes leaked inotify instances; Practice had to close 24 panes manually in `b-20261214-1559-e064`).
- **Root cause:** `herdr pane close <id>` closes unconditionally without server-side occupant, focus, or sole-pane-tab guards; client-side `get` + `close` races with focus and live turns.
- **Concrete fix:** Implement atomic `pane.close_if` RPC and `herdr pane close --if-agent NAME --if-status idle|done --if-unfocused --preserve-tab` in `/mnt/work/projects/herdr` (cross-division dependency on `herdr:ovr` + owner approval for Herdr server cutover), then wire `agent-ops clean` to require it. Coordinates with [pane reaping plan](2026-12-14-pane-reaping-and-held-surfacing.md).

### Gap 18 (P3, Companion Ready): Herdr wrapper CLI gaps (`herdr-layout`, `herdr-ssh-keeper`, `notification-agent-session`)
- **Evidence:** Direct audit of `~/.local/bin/herdr-layout`, `~/.local/bin/herdr-desktop-pane`, `~/.local/bin/notification-agent-session`, `~/.local/bin/herdr-ssh-keeper`, `~/.local/bin/peer-ssh`, and `~/.local/bin/herdr-*.backup.*` (10+ backup files sitting on `PATH`).
- **Root cause:**
  - `herdr-layout list` outputs bare names with no timestamps/counts or `--json`; refuses non-default `HERDR_SOCKET_PATH`, blocking isolated sandbox testing.
  - `notification-agent-session resolve` lacks `--json`, and `open` lacks `--dry-run`.
  - `herdr-ssh-keeper status` lacks `--json` and `peer-ssh` lacks `--check HOST` (forcing adhoc `ssh -O check`).
  - Installer backups of `herdr-agent-labels` and `herdr-layout` accumulate directly in `~/.local/bin/`.
- **Concrete fix:** Add `--json` to `herdr-layout list`, `herdr-ssh-keeper status`, and `notification-agent-session resolve`; add `--dry-run` to `notification-agent-session open` and `--check` to `peer-ssh`; allow explicit `--session` / `--socket` opt-in on `herdr-layout`; move `.backup.*` artifacts from `~/.local/bin/` to `${XDG_STATE_HOME:-$HOME/.local/state}/herdr-wrappers/backups/`.

## Units

Ready `agent-practice-ops` units for `practice:ovr` to initialize into a ticked run under its standing remit (excluding Gaps 1–2 already in progress in `d-20261214-2337-f6e8` and `d-20261214-2337-b799`, companion-repo items, and owner-tier items):

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| hook-python-compat | Guard hook path matching and interpreter selection for Python 3.12 venvs | agent-ops-hooks, agent_ops.claims, agent_ops.rules, agent_ops.module_scope, agent_ops.landing, agent_ops.sprawl_approvals, tests.hook | - | yes | `just test plugin/tests/test_hook_files.py plugin/tests/test_hook.py` |
| notification-arg-order | Put title before flags in interactive herdr notification hint | agent_ops.interactive | hook-python-compat | no | `just test plugin/tests/test_interactive.py` |
| dispatch-provider-exclude | Add dispatch --exclude and host.toml provider-hold filtering | agent_ops.quota_select, agent_ops.dispatch, agent_ops.oversee, tests.dispatch | hook-python-compat | no | `just test plugin/tests/test_quota_select.py plugin/tests/test_dispatch_worker.py` |
| handoff-show-and-deliver | Add handoff show, explain deliver holds, and enrich ack refusals | agent_ops.handoff_cli_parser, agent_ops.handoffs, agent_ops.message_pointer, tests.handoffs, tests.message-pointer | hook-python-compat | no | `just test plugin/tests/test_handoffs.py plugin/tests/test_message_pointer.py` |
| brief-and-decision-show | Add brief show, decisions show, sprawl-grant list, and verify diagnostics | agent_ops.divisions, agent_ops.list_views, agent_ops.decisions, agent_ops.sprawl_approvals, tests.context_filtering, tests.decision-workflow | hook-python-compat | no | `just test plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_decision_queue.py plugin/tests/test_sprawl_grant.py` |
| message-remote-and-show | Add message --machine, machine:pane syntax, list/show, and check-stale help | agent_ops.message, tests.message, tests.message-receipts | hook-python-compat | no | `just test plugin/tests/test_message.py plugin/tests/test_message_receipts.py` |
| rotate-handoff-receipt | Emit explicit status, event, and --json receipt from oversee --rotate --handoff-pane | agent_ops.leader_lifecycle, agent_ops.oversee | hook-python-compat | no | `just test plugin/tests/test_oversee.py plugin/tests/test_rotation_guard.py` |
| offload-inspect | Add offload agents, offload read, and offload quota inspection subcommands | agent_ops.offload, tests.offload | hook-python-compat | no | `just test plugin/tests/test_offload.py` |
| dispatch-inspect-reconcile | Add dispatch list/show, stale-check reasons, and lead dispatch reconcile | agent_ops.dispatch, agent_ops.oversee, tests.dispatch, tests.oversee-dispatch | dispatch-provider-exclude | no | `just test plugin/tests/test_dispatch_worker.py plugin/tests/test_oversee_dispatch.py` |
| desks-and-ergonomics | Add desks --json/age/model, handoff --division alias, summary-file, and garden notify help fix | agent_ops.desks, agent_ops.handoff_cli_parser, agent_ops.handoffs, agent_ops.divisions, agent_ops.garden, tests.garden | handoff-show-and-deliver, brief-and-decision-show | no | `just test plugin/tests/test_desks.py plugin/tests/test_garden.py plugin/tests/test_handoffs.py` |

Note on Sprawl budgets: before initializing the ticked run, `practice:ovr` should re-measure headroom after `d-20261214-2337-f6e8` and `d-20261214-2337-b799` land, because `agent_ops.oversee` (`1102`), `agent_ops.leader_lifecycle` (`1661`), `agent_ops.handoffs` (`774`), `agent_ops.dispatch` (`857`), and `agent_ops.message` (`1522`) have tight caps and may need bounded lead grants under `b-20261214-0919-81d3`.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | ---: | ---: | ---: | --- |
| New modules or packages | 0 | 0 | 0 | All 10 ready units stay inside existing chartered `agent_ops.*` and `tests.*` modules. |
| New external services or daemons | 0 | 0 | 0 | Existing CLI commands, hooks, and systemd timers run all behavior. |
| New protocols or wire formats | 0 | 0 | 0 | Reuses existing JSON state stores, `--json` CLI output, Herdr socket API, and `peer-ssh`. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Extends existing argparse subcommands, `divisions`/`briefs`/`handoffs`/`message` stores, and runners directly. |
| New lines, estimated | 1500 | 1250 | 0 | Estimated ~80–160 source + test lines per ready unit across 10 small CLI units; existing per-module Sprawl caps govern measured sizes at build time. |

## Library search

Not needed: every ready unit reuses Python standard-library `argparse`, `json`, `pathlib`, and `tomllib` alongside Agent Ops's existing `commands.make_runner`, `divisions`, `briefs`, `handoffs`, `decisions`, `offload`, and Herdr/SSH runners.

## Companion-Repo and Owner-Tier Routing

### Companion repositories (ready for branch work under `practice:ovr` / `sys:ovr`)
1. **`agent-practice-quota-select`:** Honor persistent `exclusions.json` in `pick`/`status`/`doctor` (Gap 3) and always include `scores` in `status` even when an override is active (Gap 16).
2. **`agent-quota` (branch only; live install held under `b-20261214-1333-ef9c`):** Add `exclude set|show|clear`, add `--task`/`--effort` to `override set`, add `--json`/`--no-refresh` to `status`, and add `--exclude`/`--no-refresh` to `pick` (Gaps 3, 16).
3. **Herdr wrapper scripts (`herdr-layout`, `machine-configuration-omarchy-main`):** Add `--json`/`--dry-run`/`--check`/`--session` options and relocate `~/.local/bin/herdr-*.backup.*` into XDG state (Gap 18).

### Items to route to `oversee` as qualified decision briefs (owner-tier)
1. **Persistent provider hold contract & `agent-quota` live install (Gaps 3, 16):** Authorizing the shared `exclusions.json` + scoped `override --task/--effort` schema and lifting `b-20261214-1333-ef9c` once isolated sandbox-install receipts pass, so provider holds such as `b-20261214-1105-bc8f` are enforced mechanically instead of relying on desk discipline.
2. **Herdr server-side `pane.close_if` & notification parser cutover (Gaps 4, 17):** Coordinating with `herdr:ovr` on `pane.close_if` (`b-20261214-1441-fa03`) and `herdr notification show` option-order fix (`b-20261214-2252-b687`), and seeking owner authorization when ready for a Herdr server cutover.
