---
kind: plan
status: built
created: 2026-12-20
last_verified: 2026-12-21
---

# Consolidate duplicate briefs and handoffs, and stop filing new copies

Add two things to Agent Ops. First, a deterministic consolidation pass in garden that groups open briefs, handoffs and findings by a shared cause key into one survivor per division and key, links the merged copies to it, and closes them with a reversible receipt. Second, a dedupe gate at filing time, so that `brief add`, `handoff add`, garden intake and dispatch follow-ups update a matching open item instead of filing a new one. Both use the same pure key function and no LLM. Both ship report-only first. This plan is the design for owner directive `h-20261220-0156-3150`; implementation is a separate dispatch.

## Agent Index

- **Kind:** plan
- **Status:** built
- **Read when:** implementing or changing garden consolidation, filing-time dedupe of briefs or handoffs, cause keys, consolidation receipts, or the `agent-ops consolidate` command.
- **Search terms:** garden consolidation, dedupe gate, filing-time dedupe, cause key, duplicate handoffs, duplicate briefs, Class-Level Architecture Finding, merged_into, consolidation receipt, undo consolidation, report-only rollout.

## Most of the backlog is one finding filed many times

Counts were read from `~/.local/state/agent-ops/` on 2026-12-19 at master `61feee3`.

- **Handoffs.** `handoffs/agent-practice.json` holds 1,868 handoffs, 1,848 not done. 1,795 of the open ones are titled `Class-Level Architecture Finding`. All 1,795 are already delivered. Their messages have 1,577 distinct texts, and many differ only in their trailing commit list. The next groups are 26 `Garden escalation (...)` handoffs and 3 `[low priority] Refactor Sprawl debt in ...` handoffs.
- **Briefs.** `briefs/agent-practice.json` holds 1,080 briefs, 734 open: 617 `info`, 77 `blocker`, 40 `decision`. Repeated titles include 12 `Ready-work check <n> disposition`, 6 `Garden guardrail dispatched: systemd: failed user ...` and 5 `Garden guardrail dispatched: handoff: delivered wi...`.

The cause of the largest group is in `garden_recurrence_batch._queue_review` (`garden_recurrence_batch.py:24`). It sets the receipt to `h-garden-esc-review-` plus the SHA-256 of the whole finding line. That line ends in `| commits <sha>, <sha>, ...`. When one more fix commit lands on the same path, the line changes, the digest changes, and a new handoff is filed. The old one is never closed. Fixing the key here removes most of the inflow; consolidation removes the backlog.

## What dedupes today, and why it is not enough

- **Exact brief reuse.** `briefs.add_brief(..., reuse_open=True)` (`briefs.py:58`) returns an open brief only when every field except `id` and `created` is identical. A changed number in the title or summary defeats it. `merge_open` lets a caller append to an open thread, but only callers that pass it get that.
- **Handoff receipts.** `handoffs.add_handoff(receipt=...)` (`handoffs.py:102`) uses the receipt as the handoff ID, so a repeated receipt refreshes the existing item. Garden Sprawl intake passes `debt.dedup_key` (`garden.py:173`), which is per repository, so each repo still gets its own `Refactor Sprawl debt` handoff.
- **Owner questions.** `decision_dialog` builds a `semantic_key` (`decision_dialog.py:113`) and `decision_queue` reuses the row with that key (`decision_queue.py:54`). This covers owner dialogs only.
- **Prune.** `garden_prune` archives by age and resolution only (`garden_prune.py:108`). It never compares two items.

Each mechanism is local to one filer. There is no shared key, no grouping of existing items, and no record that one item replaced another.

## One key function, two callers

A new module, `agent_ops.consolidate`, owns the cause key, grouping, the receipt store and undo. Filers and garden call it; it calls no filer. The Sprawl entry as merged in 07ab324 for the report-only phase, abridged: the live entry also carries `reason` and `capabilities = []`.

```toml
[[module]]
name = "agent_ops.consolidate"
paths = ["plugin/scripts/agent_ops/consolidate*.py"]
tests = ["plugin/tests/test_consolidate*.py"]
budget_lines = 900
owns = "Deterministic cause keys and read-only consolidation reports for open briefs and handoffs."
may_import = ["agent_ops.divisions_io", "agent_ops.handoff_records", "agent_ops.tools"]
consumers = ["agent_ops.cli", "agent_ops.garden_prune"]
```

`consolidate_keys.py` is pure: it takes a record and returns a key or `None`. It does no I/O, so every key is replayable in tests. `consolidate_records.py` reads candidates and protection markers from the existing stores. `consolidate_holds.py` reads open merge holds and rejects the same malformed rows, missing fields and duplicate IDs as `_merge_hold_store.read_store`, so a bad store stops a pass instead of unprotecting holds. `consolidate.py` plans a pass. `consolidate_cli.py` adds the command; `cli` passes it the brief decoder, so the module stays a leaf with no edge back to `cli`, `divisions` or `merge_holds`. Unit 4 adds `consolidate_store.py` for the receipt log; the glob already covers it.

Callers change as follows, each inside its existing module:

| Caller | Module | Change |
|---|---|---|
| `briefs.add_brief` | `agent_ops.briefs` | When `dedupe=True`, look up an open brief with the same cause key and update it. |
| `handoffs.add_handoff` | `agent_ops.handoffs` | When no receipt is given, use the cause key to find an open handoff and update it. |
| `garden_recurrence_batch._queue_review` | `agent_ops.garden` | Build the receipt from the cause key, not the full line. |
| `garden._intake_line` | `agent_ops.garden` | Key Sprawl debt by rule and division, not by repo. |
| `garden_prune.run_upkeep` | `agent_ops.garden_prune` | Call `consolidate.run_for_garden` before age pruning. |
| dispatch follow-up filing | `agent_ops.dispatch` | File follow-ups through the gated `add_brief` and `add_handoff`. |

The report-only phase added edges from `cli` and `garden_prune` to `agent_ops.consolidate`, and from it to `divisions_io` and `handoff_records`. The filing gate will add edges from `briefs`, `handoffs`, `garden` and `dispatch`. They need one lead grant with expert review under the standing new-module authority; none of them expires, so `max_accepted` does not change. If `briefs` or `handoffs` cannot import a new module without a cycle, the lookup moves into `consolidate` and the filers receive the key as an argument instead.

The scope test for implementation: nothing here adds a database, a daemon, a background service or an LLM call. If an implementer finds they need one, the work has outgrown this plan.

## Cause keys are built from fields, never from prose similarity

A cause key is the string `<kind>:<division>:<parts>`, SHA-256 hashed to 24 hex digits. Each rule names the fields it uses. A record no rule matches gets no key and is never merged. Adding a rule is the only way to widen matching.

Before any text enters a key it is normalized the way the thrash breaker normalizes need text: lowercase, collapse whitespace, replace hex runs of 7 or more characters with `<sha>`, integers with `<n>`, and absolute paths with their path relative to the repo root.

| Rule | Applies to | Key parts |
|---|---|---|
| `class-finding` | handoffs whose title starts `Class-Level Architecture Finding` | division, repo path, `path:` target from the message. The trailing `| commits ...` list is dropped. |
| `garden-escalation` | handoffs titled `Garden escalation (...)` | division, sorted escalated finding IDs. |
| `guardrail-dispatched` | briefs titled `Garden guardrail dispatched: <source>: <finding>` | division, source, normalized finding. |
| `ready-work` | briefs titled `Ready-work check ...` | division, normalized title. |
| `exact` | any brief or handoff | division, kind, severity, normalized title, normalized body. This replaces exact-match `reuse_open`. |

Two kinds of record get no key:

- **Sprawl intake.** Intake itself files one handoff per debt rule and division, with one line per repository, so there is nothing left to group. Older per-repository records truncate their module lists. Intake folds an older record with no linked run into the new ones. Once a record is delivered or has a run, new repositories go into the next record.
- **Gate briefs.** The merge reads the newest gate brief and needs the full commit hash it names. Keys drop hashes, so folding two gate briefs could close the one that names the tip.

The rules are an ordered table in `consolidate_keys.py`; the first match wins. A test asserts each rule on invented records that keep the producers' title shapes.

## What is never merged or closed automatically

Consolidation skips an item, and the gate files a new one, when any of these holds:

- The brief is a `decision` or a `blocker`. Two decisions may look alike and need different answers, and an open `decision` or `blocker` holds integration. The pass may report them as candidates, never close them.
- The item records an owner ruling or an owner question: anything with a `semantic_key` in the decision queue, or a handoff from the owner desk.
- The item is held: a merge hold names it, it belongs to a paused or held run, or its division is paused.
- The handoff has `runs` attached or is being worked, meaning it was delivered and has a live session bound to it.
- The item is younger than one garden interval, default 1 hour, so two filers racing for the same key do not close each other's fresh work.

Only `info` briefs and handoffs are closed. Merging never deletes a record.

## Consolidation is reversible and leaves a receipt

For each group of two or more eligible open items with the same division and key, the pass picks a survivor and closes the rest.

1. **Survivor.** The oldest open item, so links that already point at it stay valid. Ties break on ID.
2. **Survivor update.** Its body gains a `Merged items` section listing each merged ID, its title and its `created` time, plus a count. For `class-finding` the union of commit SHAs is kept. Its priority becomes the highest in the group.
3. **Merged copies.** Each gets `merged_into: <survivor id>` and is closed: `resolved` for a brief, `done` for a handoff, both set to the pass time. Closing through these existing fields keeps them out of every current list without a schema change for readers.
4. **Receipt.** One JSON line per group goes to `~/.local/state/agent-ops/consolidate/receipts.jsonl`: receipt ID `c-<time>-<hex>`, rule, key, survivor ID, merged IDs, each merged item's prior `resolved` or `done` value and prior priority, and the survivor's body before the update.

`agent-ops consolidate undo <receipt-id>` restores the survivor body and every merged item's prior fields, drops `merged_into`, and appends an `undone` line. Undo refuses when a merged item has changed since the pass, and names it. The receipt log is append-only, so a garden run and an undo never rewrite each other.

The new optional field `merged_into` must round-trip through `Brief.from_dict` and the handoff decoder in `handoff_records`. Old records without it decode as before. A writer that lacks the field must preserve it, which the decode tests cover.

## The filing gate updates the open match instead of adding

At filing time the caller computes the cause key, then, under the division file lock it already holds:

- **Match found, eligible.** Update the open item: append the new body under a dated `Update` heading, raise priority if higher, keep the original ID and `created`, and record `refiled` with the count and the last time. Return the existing item, so the caller's printed ID stays stable. A `blocker` or `decision` that matches an open one of the same severity appends rather than duplicates; it does not close anything.
- **No match, or the match is excluded by the list above.** File a new item as today.
- **A done or archived match.** File a new item and add `follows: <old id>`. A problem that came back is news.

`brief add` and `handoff add` gain `--no-dedupe` for the rare case where a person means a second item. Garden and dispatch never pass it.

Wake behaviour does not change for a new item. An update to an existing `blocker` wakes the desk again only if the earlier wake is older than the recurrence window that `dispatch_wake` already uses, so a looping filer cannot page the lead every tick.

## Command surface

- `agent-ops consolidate --division <d> [--apply]` plans a pass. Without `--apply` it prints the groups it would merge, by rule, with counts, and writes nothing. With `--apply` it writes the changes and receipts.
- `agent-ops consolidate undo <receipt-id>` reverses one group.
- `agent-ops consolidate receipts [--division <d>]` lists receipts.
- `agent-ops garden --prune` runs consolidation for each division before the age prune, in whichever mode the rollout stage sets.

## Proving it on a fixture with before and after counts

Verification lives in `plugin/tests/test_consolidate*.py` with a fixture under `plugin/tests/fixtures/consolidate/`. The fixture is an invented sample: 200 handoffs and 100 briefs that keep the producers' title shapes. It includes:

- 120 `Class-Level Architecture Finding` handoffs over 30 path targets, some differing only in commit lists.
- 6 `Refactor Sprawl debt` handoffs, which stay untouched.
- 12 `Ready-work check` briefs, 6 guardrail briefs, gate briefs for 3 runs.
- Items that must survive untouched: 5 `decision` and 5 `blocker` briefs with near-identical titles, one handoff with a bound run, one held item, one item younger than an hour.

The tests assert:

1. **Counts.** Open items before and after per rule match a table in the test, for example 120 → 30 class findings. The decision, blocker, held, bound and fresh items keep their count and their bytes.
2. **Determinism.** Two passes over the same input produce identical files and receipts. A second pass over the output merges nothing.
3. **Undo.** Applying then undoing every receipt restores the input files byte for byte.
4. **Gate.** Re-filing each fixture item through `add_brief` and `add_handoff` on the consolidated output creates no new open item, and re-filing a done one creates a new item with `follows`.
5. **Inflow.** `_queue_review` called twice for the same path with different commit lists returns the same handoff ID.

The dispatch that implements this also runs `agent-ops consolidate --division agent-practice` in report mode against a copy of the live state and records the before and after open counts in its gate brief.

## Work units and budgets

Each unit is one dispatch and lands with `just ci` green.

| Unit | Scope | Added lines, source plus tests |
|---|---|---|
| 1. Keys and fixture | `consolidate_keys.py`, the fixture, key tests | 300 |
| 2. Inflow fix | Cause-keyed receipt in `garden_recurrence_batch`, Sprawl intake key in `garden` | 80 |
| 3. Plan and report | `consolidate.py` planning, `consolidate_cli.py` report mode, count tests | 250 |
| 4. Apply, receipts, undo | `consolidate_store.py`, `merged_into` round-trip, undo tests | 250 |
| 5. Filing gate | `briefs`, `handoffs`, dispatch follow-ups, gate tests | 150 |
| 6. Garden wiring | `garden_prune.run_upkeep` calls consolidation by rollout stage | 50 |

The new module's 900-line budget covers units 1, 3 and 4 with margin. Units 2, 5 and 6 add to existing modules; each checks its module budget before landing and asks the lead for a raise only if Sprawl reports one.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation budget is one new module, `agent_ops.consolidate`, no service, no new wire format beyond one append-only JSONL receipt log, no new layer, and about 1,080 lines across the six units above.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Design only; `agent_ops.consolidate` is budgeted for implementation in the prose above. |
| New external services or daemons | 0 | 0 | 0 | Consolidation runs inside garden and the existing filers. |
| New protocols or wire formats | 0 | 0 | 0 | Receipts are JSON lines; `merged_into`, `refiled` and `follows` are optional fields on existing records. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Keys are one pure function table; filers keep their own write paths. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

not needed: the keys are exact field matches over Agent Ops' own records, written under its existing file locks. Fuzzy or record-linkage libraries such as dedupe or rapidfuzz score similarity, which this design rules out because a merge must be deterministic and explainable from fields.

## Rollout starts report-only

1. **Report.** Land units 1 to 4 and 6 with garden calling consolidation in report mode. Garden's markdown gains a `Consolidation` section with groups and counts per rule. Nothing closes. Unit 2 lands too, because fixing the inflow key changes no existing item.
2. **Gate in report mode.** Land unit 5 with the gate logging `would-update <id>` lines to the ledger and filing as today. Run for at least two garden cycles and read the log for false matches.
3. **Apply for handoffs.** The lead turns on apply for the `class-finding` and `garden-escalation` rules. These cover about 1,820 of the 1,848 open handoffs. Check the receipts, and undo any wrong group.
4. **Apply for briefs and the gate.** Turn on the brief rules and the live gate after stage 3 has run clean for a day.

Each stage is a config switch, `consolidate_mode = "report" | "apply"` per rule in the Agent Ops config, read by garden and the filers. Going back a stage is setting the switch back; receipts make any applied pass undoable.

## Open questions for the lead

- Should the survivor be the oldest item, as planned, or the newest, whose text is current? Oldest keeps links valid; the body update carries the new text either way.
- The 1-hour freshness guard assumes garden runs hourly. If garden runs less often, the guard should read the actual interval.

## Acceptance contract

```toml
[[unit]]
id = "1"
title = "Keys and fixture"
check = [
  { kind = "path", path = "plugin/scripts/agent_ops/consolidate_keys.py" },
  { kind = "pytest", node = "plugin/tests/test_consolidate.py::test_owner_handoffs_have_no_key" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_keys.py::test_built_brief_rules_match_real_titles" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_keys.py::test_built_handoff_rules_match_real_titles" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_keys.py::test_gate_briefs_have_no_key" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_keys.py::test_sprawl_intake_handoffs_have_no_key" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_fixture.py::test_fixture_counts_by_rule" },
]

[[unit]]
id = "2"
title = "Inflow fix"
check = [
  { kind = "pytest", node = "plugin/tests/test_garden_recurrence.py::test_queue_review_same_path_new_commits_same_id" },
  { kind = "pytest", node = "plugin/tests/test_garden.py::test_sprawl_intake_keyed_by_rule_and_division" },
]

[[unit]]
id = "3"
title = "Plan and report"
check = [
  { kind = "path", path = "plugin/scripts/agent_ops/consolidate_cli.py" },
  { kind = "pytest", node = "plugin/tests/test_consolidate.py::test_report_projects_counts_without_writing" },
  { kind = "cli", argv = ["plugin/scripts/agent-ops", "consolidate", "--help"], expect = "--division" },
]

[[unit]]
id = "4"
title = "Apply, receipts, undo"
check = [
  { kind = "path", path = "plugin/scripts/agent_ops/consolidate_store.py" },
  { kind = "cli", argv = ["plugin/scripts/agent-ops", "consolidate", "--help"], expect = "--apply" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_store.py::test_undo_restores_bytes" },
]

[[unit]]
id = "5"
title = "Filing gate"
check = [
  { kind = "cli", argv = ["plugin/scripts/agent-ops", "brief", "add", "--help"], expect = "--no-dedupe" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_gate.py::test_refile_creates_no_new_open_item" },
]

[[unit]]
id = "6"
title = "Garden wiring"
check = [
  { kind = "path", path = "plugin/scripts/agent_ops/garden_prune.py" },
  { kind = "pytest", node = "plugin/tests/test_bounded_lists_and_garden_prune.py::test_upkeep_reports_consolidation" },
]
```
