---
kind: plan
status: draft
created: 2026-12-28
last_verified: 2026-12-28
---

# Scope ready-work receipt retirement to one fingerprint

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** changing how ready-work decision briefs retire, close, collapse in the Garden
  digest, or consolidate; or reworking the failed proof `7ab8b2b`.
- **Search terms:** ready-work receipt, retire_ready_work, fingerprint, ready-work key,
  merged_into, deferrals, auto-close, garden digest collapse, consolidate brief_key,
  test_brief_supersede.
- **Source:** handoff `h-20261228-2012-be15`, root cause `b-20261228-2054-74d1`, failed gate
  `b-20261228-2105-c504` for commit `7ab8b2b90246801181748dfced9f2ca97c93fddc` on branch
  `dispatch/d-20261228-2055-b701`, relayed in dispatch `d-20261228-2106-1af6`.

## Goal

A new ready-work receipt retires only older receipts for the same fingerprint. Two snapshots
that alternate in one division keep their own open receipts. An older receipt can no longer
override a newer decision about the same item. Legacy receipts without a key keep today's
behavior.

## The bug and why the first fix failed

`brief_store.add_brief` calls `brief_evidence.retire_ready_work` on every add. That function
resolves every open ready-work brief in the division with `merged_into=<new id>`. It matches on
the title prefix `Ready-work check` alone (`Brief.is_ready_work`, `brief_codec.py:87`). In
`agent-practice` the fingerprints `fd15facb6963` and `ef86756e004e` alternated, so each receipt
retired the other one. The chain `b-20261228-2049-0985` → `2050-8813` → `2051-ba08` →
`2052-fa8b` shows it.

Commit `7ab8b2b` limited retirement to the same validated key on the first summary line. Its
tests passed, but `just ci` failed 1 of 4824 tests:
`test_brief_supersede.py::test_newer_ready_work_check_retires_older_ones_in_its_division`. That
test files keyless receipts and expects a newer one to retire an older one. `7ab8b2b` left all
keyless receipts open forever instead. The independent reviewer also found that open older
receipts would now feed stale `defer` lines into `ready_work_evidence.deferrals`, and that the
digest and consolidation still group across fingerprints.

Keep `7ab8b2b` and its branch unchanged as evidence. Build the fix fresh from `2ece579`.

## Which flagged surfaces need changes

Each surface was read at `2ece579`.

| Surface | Change? | Reason |
| --- | --- | --- |
| `brief_evidence.py` `retire_ready_work` | Yes | The bug. |
| `brief_codec.py` `Brief` | Yes | One shared key parser; the `is_ready_work` docstring says "newest one in a division supersedes the rest", which becomes false. |
| `ready_work_evidence.py` `deferrals`, `_retire_dispositions` | Yes | Older receipts stay open now. Their `defer` lines would count as `wait` and could block an item the lead has re-decided. The key line also stops a receipt from ever auto-closing, because the line count includes it. |
| `brief_garden_digest.py` `_collapse_superseded` | Yes | Keys ready-work by `("ready", division)`, so one open receipt hides the other fingerprint's. |
| `consolidate_keys.py` `brief_key` | Yes, small | Normalizes the 12-hex fingerprint in the title to `<sha>`, so two open `info` ready-work briefs with different fingerprints share a cause key and can merge. Decisions are protected in `consolidate_records.brief_candidates`, so only `info` receipts are exposed. Pre-existing. |
| `desk_ready_snapshot.py` `format_wake_body` | Yes, text | Tells leads to record defer lines for the key but not to put the key alone on line 1. Without that, new receipts stay keyless and keep the cross-fingerprint retirement. |
| `plugin/skills/oversee/SKILL.md` ready-work bullet | Yes, text | Same instruction for leads. |
| `guards_ready_ack.py:161` | No | Checks `merged_into` on the ready-work check handoff, not on the brief receipt. |
| `scope_admission.py:79` | No | Reads `find_info_brief` review evidence for unit scope. It never reads ready-work receipts. |
| `brief_audit_links.py` `_reference` | No | Already groups by the full `ready-work:<div>:<fp>` string. |
| `desk_ready.py` | No | Consumes `deferrals()` per item. It gains the fix without edits. |
| `test_brief_supersede.py` existing two tests | No rewrite | Both use keyless briefs. Under the legacy rule below they pass unchanged. |

## Architecture

### One key parser on the brief

Add `Brief.ready_work_key -> str | None` in `brief_codec.py`. It returns the stripped first
summary line when the brief `is_ready_work` and that line fully matches
`ready-work:<division>:<12 lowercase hex>` with `<division>` equal to `brief.division`. Anything
else returns `None`: no key, a key elsewhere in the text, a malformed key, or another division's
key. Fix the `is_ready_work` docstring to say only that the title marks a ready-work receipt.

### Retirement

`retire_ready_work(existing, created)` resolves an older open ready-work brief `b` in the same
division, with `b.created <= created.created`, when either:

1. both are keyed and `b.ready_work_key == created.ready_work_key`; or
2. `b` is keyless. Any newer ready-work brief in the division retires it, as today.

A keyless `created` therefore retires only keyless older receipts. It never retires a keyed one.
A keyed `created` never retires a keyed receipt for another fingerprint. A receipt with another
division's key counts as keyless, which matches its behavior before this change.

Historical state: the live brief ledger on the reference machine on 2026-12-28 holds 161 ready-work
briefs. 159 are keyed and 2 keyless; both keyless ones are already resolved. The legacy rule needs
no migration. It only covers receipts written before leads follow the new instruction.

### Deferral evidence ignores lines a newer receipt replaced

In `ready_work_evidence.deferrals`, before classifying lines, find for each ITEM the newest
ready-work decision, open or resolved, whose `defer` lines name it. Lines naming the same ITEM
in older ready-work decisions are superseded. Counting resolved receipts matters: if Y replaces
X's line for I and Y then closes, X's older wait must not come back.
Drop them before `_classify_deferral`: they add no `wait`,
no retry epoch and no resolved epoch. This matches what happened before: the older receipt was
resolved, and the newer one governed that item.

What stays the same:

- An ITEM named only in an older receipt keeps that receipt's deferral while its cited record
  is open. That is a genuine hold. When the record closes the item rearms as today.
- Lines in non-ready-work decisions are never superseded.
- The newest line for an ITEM classifies exactly as today, open or resolved.

### Archived receipts still replace older lines

The strict reader is `briefs.archived_briefs`, implemented in `brief_evidence.py`. The
replacement and tally logic is in `ready_work_receipts.py`, part of `agent_ops.ready_evidence`.
Budgets, limits and the baseline are unchanged. The only `may_import` change is the
`garden_prune` edge below.

The first build attempt stopped here, and the coordinator then approved this design. The
archiver can archive a superseding receipt while an older one is open:
`garden_prune._classify_brief` archives every resolved brief that no decision or merge hold
protects, and `agent-garden.service` runs `garden --prune`. On a scratch ledger, X deferred I and
J, Y deferred I, and Y was resolved and archived. X's line for I then governed again.

`deferrals` therefore also reads the division's brief archive:

- Archived receipts only mark older lines as replaced. They never create a wait, a retry epoch
  or a resolved epoch.
- The archive is read only when some ready-work receipt is open with a `defer` line. Even a
  receipt whose lines live receipts have replaced needs the read, because it may close only
  when the archive can be read.
- The read is strict. `briefs.read_briefs` skips bad lines and read errors silently, so it is
  not used.
- The read takes the archive's `file_lock`, so it never sees half of an append. Lock order is
  ledger, then archive: `garden_prune` appends while holding the ledger lock, and the reader
  takes no other lock while holding the archive lock.

When the archive exists but any record cannot be read:

- Open lines in live receipts count exactly as they would otherwise, holds included. Keeping a
  hold only delays work; releasing it could start work that still needs a decision.
- No ready-work receipt closes itself. Other decisions close as usual.
- A wait that an archived receipt had replaced can come back until the file is repaired. This
  is accepted.
- `garden_prune.run_upkeep` adds a finding for each division whose archive cannot be read. That
  needs one new import edge, `agent_ops.garden_prune` to `agent_ops.briefs`.

Measured on 2026-12-28 on a scratch copy of the `agent-practice` ledger and its 8.5 MB,
6,248-record brief archive: one `deferrals` call took a median 8 ms before this change and
54 ms after it.

### Auto-close counts only defer lines

`_retire_dispositions` closes a receipt when every line is a finished deferral. Change the line
count to exclude the receipt's own validated key line. Count a superseded line as finished.
Record superseded lines in `expired` with the superseding receipt's `created` time, marked so
they add no retry or resolved epoch; only truly expired lines add epochs, as today. A receipt
whose lines are all superseded closes at the newest superseding `created` time.
A keyed receipt whose deferrals have all ended or been replaced can now close itself.
Under the old code supersession did this.

Known limit: a keyed receipt for a fingerprint that never recurs stays open while any of its
own lines still waits on an open record. That is a genuine hold. Once every line has expired or
been superseded, it closes itself. A receipt whose items finished while their cited records
stay open lingers until those records close. Supersession across fingerprints used to hide
this. Accept it; the digest shows one row per fingerprint, so a pile-up is visible.

### Digest and consolidation group by key

`brief_garden_digest._collapse_superseded`: use `("ready", division, key)` for keyed receipts
and `("ready", division, "")` for keyless ones. The newest receipt per fingerprint shows; keyless
receipts still collapse per division, which
`test_digest_collapses_stored_ready_work_and_deferral_repeats` expects.

`consolidate_keys.brief_key`: for a ready-work title, append `brief.ready_work_key` to the
`_key(...)` parts only when it is not `None`. Keyless cause digests stay byte-identical, so
`test_built_brief_rules_match_real_titles` and stored keyless digests are unaffected.

### Lead instructions

`desk_ready_snapshot.format_wake_body`: change the sentence starting "For `ready-work:…`" to
tell the lead to title the decision brief `Ready-work check <fp> ...`, put the key alone on
its first line, then one `defer REASON REFERENCE ITEM` line per waiting item. The title prefix is
required because `ready_work_key` reads only receipts that `is_ready_work`. The body must still
contain the backticked key exactly once and no backticked placeholder, because
`exact_snapshot` rejects a notice whose backticked `ready-work:` matches are not exactly
`[key]`. Make the same change in the
`plugin/skills/oversee/SKILL.md` ready-work bullet. Check whether any test asserts the old
sentence (`rg "record one decision brief line" plugin/tests`; none found at `2ece579`).

## Tech Stack

Python 3 in the Agent Ops plugin, checked with ruff, basedpyright strict and pytest through
`just ci`. Briefs persist as JSON per division under `$XDG_STATE_HOME/agent-ops/briefs/`.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 1 | 1 | `ready_work_receipts.py`, approved by the coordinator: the logic does not fit the complexity limit of `ready_work_evidence.py`. |
| New external services or daemons | 0 | 0 | 0 | None. |
| New protocols or wire formats | 0 | 0 | 0 | Reuses the existing `ready-work:<div>:<fp>` key. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One property on `Brief`. |
| New lines | 250 | 591 | 341 | 232 source and 359 test lines. Archive reading, damaged-archive handling and their tests were added in review. |

The approval line below covers the new module only. The owner's ruling does not mention line
counts, and the owner has not approved the extra 341 lines. The independent reviewer judged the
size justified, and the coordinator accepted it on that advice.

Owner approved over-budget items: 2026-12-14: "new modules, if expert recommends, just DO THEM. I shouldn't have to approve things unless it's *creative direction* or non-preapproved installs/external *release* (push is fine)"

The owner did not review this item personally. The line above quotes the owner's standing
ruling `b-20261215-0019-6c56`, recorded in the `narrow-owner-gate-and-new-modules` decision:
expert-recommended modules go ahead without asking. Under it, an independent reviewer on
2026-12-28 recommended `ready_work_receipts.py`. The same reviewer's second pass, on
`7579a5c`, approved all seven charter findings under digest `1b908f1b9315`. Four extend the
module's existing imports to the new file. Three add the `agent_ops.garden_prune` to
`agent_ops.briefs` edge.

## Library search

not needed: the change narrows matching in existing brief, evidence, digest and consolidation
code; no new capability is added.

## Global Constraints

Docs-only planning dispatch; the unit below is the only code change it authorizes. No live
install, release, Sprawl baseline, authority, threshold or hold change.

## What this plan preserves

- **Ack:** `handoff ack` with `--dispatched` or `--hold`, and refusal of a bare ack, are untouched.
- **Authority:** `defer authority` lines keep waiting on an open decision.
- **Rearm:** Released holds, retry epochs and the cooldowns in `desk_ready._item_ready` are
  unchanged. Only superseded lines stop contributing.
- **Real actionable notices:** A changed snapshot gets a new fingerprint and its own open
  receipt. No existing notice is suppressed.
- **Valid legacy receipts:** Keyless receipts retire and collapse exactly as before.
- **Thresholds and holds:** No cooldown, limit, hold key or baseline changes.

## Implementation unit

One unit, `existing-module-fix` scope, one build worker. Base `2ece579`. No live install, no
baseline or authority change, no release.

**Write paths:**

- `plugin/scripts/agent_ops/brief_codec.py`
- `plugin/scripts/agent_ops/brief_evidence.py`
- `plugin/scripts/agent_ops/ready_work_evidence.py`
- `plugin/scripts/agent_ops/ready_work_receipts.py` (new)
- `plugin/scripts/agent_ops/briefs.py`
- `agent-practice-sprawl.toml`, only to add `ready_work_receipts.py` to `agent_ops.ready_evidence`
  and the `agent_ops.garden_prune` to `agent_ops.briefs` edge
- `plugin/scripts/agent_ops/garden_prune.py`
- `plugin/tests/test_bounded_lists_and_garden_prune.py`
- `plugin/scripts/agent_ops/brief_garden_digest.py`
- `plugin/scripts/agent_ops/consolidate_keys.py`
- `plugin/scripts/agent_ops/desk_ready_snapshot.py`
- `plugin/skills/oversee/SKILL.md`
- `plugin/tests/test_brief_supersede.py`
- `plugin/tests/test_ready_notice_evidence.py`
- `plugin/tests/test_consolidate_keys.py`

Do not edit `plugin/tests/test_desks.py`; it overlaps owner-chat work, which is why
`d-20261228-2055-b701` used another file.

**Tests to add,** all with real `briefs.add_brief` persistence under `XDG_STATE_HOME=tmp_path`:

In `test_brief_supersede.py`:

1. `test_ready_work_retires_only_matching_fingerprint`: keyed A(X), then B(Y). A stays open
   and unmerged. Then C(X) resolves A with `merged_into=C.id`; B and C stay open. This ports
   the regression from `7ab8b2b`.
2. `test_keyless_ready_work_is_retired_by_any_newer_receipt`: keyless L, then keyed K(X). L is
   resolved into K. A later keyless M does not retire K.
3. `test_other_division_key_counts_as_keyless`: a receipt in `alpha` whose first line is
   `ready-work:beta:<fp>` is retired by the next `alpha` receipt. It never retires a `beta`
   receipt.
4. `test_digest_keeps_newest_receipt_per_fingerprint`: stored X-old, Y, X-new in one division
   render X-new with `(+1 earlier)` and Y on its own line.

Keep the two existing tests in this file unchanged; both must still pass.

In `test_ready_notice_evidence.py`:

1. `test_newer_receipt_replaces_older_deferral_for_the_same_item`: receipt X defers item I on
   open blocker B1. Newer receipt Y defers I on blocker B2, then B2 resolves. `deferrals()`
   leaves I out of `waiting`, although B1 is still open. Call `deferrals(..., moment>0)` a second
time after Y auto-closes: I is still not waiting on B1.
2. `test_item_only_in_older_receipt_still_waits`: receipt X defers I on open B1; newer receipt
   Y defers only J. I stays in `waiting`.
3. `test_keyed_receipt_auto_closes_when_all_defers_end`: receipt with the key line and one
   capacity line whose queue row has vanished resolves when `deferrals(..., moment>0)` runs.
   A receipt with a non-key free-text line still does not close. A receipt whose every line is
   superseded closes at the superseding receipt's `created` time and adds no epoch.
4. `test_wake_body_keeps_one_exact_key`: `exact_snapshot` accepts the new `format_wake_body`
   output, and the body names the `Ready-work check` title and the key-on-line-1 rule.

In `test_consolidate_keys.py`:

1. `test_ready_work_cause_key_includes_fingerprint`: two `info` ready-work briefs with titles
   differing only in fingerprint and different first-line keys produce different cause keys.
   A keyless pair still produces the same digest as at `2ece579`.

**Gate:** `wait-for-cpu`, then with `TMPDIR` on the machine's scratch drive:

```sh
uv run --project plugin pytest \
  plugin/tests/test_brief_supersede.py \
  plugin/tests/test_ready_notice_evidence.py \
  plugin/tests/test_consolidate_keys.py \
  plugin/tests/test_brief_reconcile.py
```

Then `agent-ops verify --base 2ece579f068176720d4424a9445ab75208a50419 --candidate HEAD --run`
(tier full, `just ci`). Before landing, run one independent `python-reviewer` pass.

**Stop and report** if `test_desks.py`, a Sprawl baseline or any path outside the list above
and this plan file needs a change.
