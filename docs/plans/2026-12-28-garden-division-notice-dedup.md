---
kind: plan
status: draft
created: 2026-12-28
last_verified: 2026-12-28
---

# Split Garden finding identity out of garden_obsolete so notice dedup can land

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** landing the Garden division notice dedup from `45d82fd`, changing how Garden
  decides a division finding is new, or editing `garden_obsolete.py` or
  `garden_division_findings.py`.
- **Search terms:** garden division notice dedup, division-findings.json, finding identity,
  Observed, rising sprawl fails, garden-div key generation, file-complexity garden_obsolete,
  garden_division_findings.
- **Source:** cause and fix scope `b-20261228-2203-1955`; failed gate `b-20261228-2219-b479`;
  predecessor commits `5f6e4be` and `45d82fde73797c4a3663b6dcd727dcb635ec2154` on
  `dispatch/d-20261228-2204-f4b4`; base `c4bf2131a1d5e3948011ae0aea8f4e292de96954`.

## Goal

Land the behavior of `45d82fd` unchanged, with every one of its tests, by moving finding
identity and the durable division record into a new module,
`agent_ops.garden_division_findings`. After the move, no file breaks the file-complexity
limit and Sprawl reports no failure other than the new-module approval below.

## Why the predecessor failed and why a split is needed

`45d82fd` passed lint, typecheck and 4855 tests, with 2 skipped. Sprawl failed it on one
finding: `smell-file-complexity` on `plugin/scripts/agent_ops/garden_obsolete.py`.

That smell sums lizard's cyclomatic complexity over every function in a file and fails above
50. Measured with lizard 1.26.2:

| File | Sum of function complexity |
| --- | --- |
| `garden_obsolete.py` at base `c4bf213` | 41 (9 functions) |
| `garden_obsolete.py` at `45d82fd` | 89 (19 functions) |

The finding-identity code that `45d82fd` added accounts for 38 of the 89: `identity` 2,
`_number` 3, `_parse` 8, `Observed.__init__` 2, `locked` 1, `_load` 3, `generation` 1,
`changes` 6, `record` 12. Trimming in place cannot remove 39 points without dropping
behavior the tests require, so the plan splits the file.

Moving those functions alone leaves `garden_obsolete.py` at 51, still one over the limit.
Two small changes bring it to 47, a margin of 3. Both are described in the steps below.

## Behavior after the split and its review fixes

The split started as a move of `45d82fd`. An independent review of the split (`853d45e`) found
lost and repeated notices, and the rules below include the fixes.

- A division is told only of a new finding identity or a rising Sprawl fail count. A rise is
  stated with its delta, for example `se-llm: sprawl fails 669->672 (+3)`.
- Warning-only changes, counter changes and falling fail counts update the record without a
  notice.
- Identity blanks only the fields detectors count with: `xN` occurrences, decision ages,
  unpushed commit counts, archive totals, stall seconds, loop-health and cache figures and
  similar, listed in `_COUNTERS`. Other numbers, such as a PR number, stay distinct. A new
  detector with a counter needs a pattern there.
- Repositories with the same directory name share one Sprawl identity, and their fail counts
  are summed. While one of them is unavailable, the stored total does not fall.
- A repository this scan checked and found clean loses its stored fail count, so a later fail
  is new. A check that timed out or was unavailable keeps the count.
- The notice key is `garden-div:<division>:<generation>:<digest>`. It has no day, so
  unchanged findings do not re-send at midnight. The generation rises with every queued
  notice, while a retry reuses its key. A missing or damaged record restarts the generation
  from the clock in epoch seconds, so it cannot match an older key.
- Lock order: the `unpushed-told.lock` file first, then `division-findings.lock`. Both are held
  across compare, queue and store, and `unpushed-told` is reloaded under its lock.
- A failed queue keeps the old record for new identities and risen counts, so the next run
  retries.
- An identity unseen for 7 days (`FORGET_AFTER = 7 * 86400`) is forgotten and is no longer
  compared. A partial scan keeps its baseline until then.
- An unpushed row its recipient has not had is sent even when the finding was seen before.
- The record stays at `<state>/garden/division-findings.json` with the same JSON shape. A
  record with a damaged row is now discarded whole.

The oversee digest in `garden.py` still reads `unpushed-told` outside the lock, so two
overlapping runs can both alert oversee. `garden.py` is outside this plan's files.

No warn-growth threshold is added, as `b-20261228-2203-1955` recommended. No live install is
part of this plan.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 1 | 0 | `agent_ops.garden_division_findings`; the file-complexity limit leaves no room in `garden_obsolete.py`. |
| New external services or daemons | 0 | 0 | 0 | None. |
| New protocols or wire formats | 0 | 0 | 0 | Keeps the `division-findings.json` shape and `garden-div` key from `45d82fd`. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One 4-line method, `Observed.news`. |
| New lines | 30 | About 14 net | 0 | Code moves; 191 + 152 lines replace 329, plus 1 test import line and 15 charter lines. |

The new-module budget of 1 comes from the lead's dispatch for `d-20261228-2219-4e4d`:
"Reduce file complexity in-place if maintainable, otherwise split finding identity and
observation persistence into garden_division_findings with exact charter paths." The Sprawl
`limit-weakening` approval below is a separate step.

## Library search

not needed: the change moves existing code into a new file and adds no capability.

## Steps

Build on top of the predecessor, so its two commits stay in history. Create the worktree from
`45d82fd`, or merge `dispatch/d-20261228-2204-f4b4` into the new branch first. Do not squash
or rewrite `5f6e4be` or `45d82fd`.

### 1. Create `plugin/scripts/agent_ops/garden_division_findings.py`

Move these from `garden_obsolete.py` byte for byte, starting at the comment
`# Whole-number tokens and trailing ...` and ending before `def notify_division(`:
`_VOLATILE`, `_SPRAWL`, `FORGET_AFTER`, `identity`, `_Seen`, `_Record`, `_number`, `_parse`
and `Observed`.

Give the new file this header:

```python
"""Each division's Garden finding identities and the Sprawl fail counts last seen."""

from __future__ import annotations

import fcntl
import json
import re
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, NamedTuple, cast

from agent_ops import divisions, paths

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from pathlib import Path
```

Add one method to `Observed`, placed before `record`. It takes over the merge that
`tell_division` did inline:

```python
    def news(self, division: str, lines: Sequence[str], fresh: set[str]) -> list[str]:
        """The changes, plus each fresh unpushed row the recipient has not had."""
        items = self.changes(division, lines)
        return items + [x for x in lines if x in fresh and x not in items]
```

The result is the same list, in the same order, that `45d82fd` built in `tell_division`.

### 2. Shrink `plugin/scripts/agent_ops/garden_obsolete.py`

- Delete the moved block.
- Imports: drop `fcntl`, `json`, `re`, `contextmanager`, `NamedTuple`, `cast` and
  `Generator`. Keep `suppress`, `sha256`, `Path` and `TYPE_CHECKING`. Add
  `garden_division_findings` to the `from agent_ops import (...)` list.
- In `tell_division`, construct `garden_division_findings.Observed()` and replace the three
  lines that build `items` with:

  ```python
          # An unpushed row the recipient has not had is news even if seen before.
          items = observed.news(div.name, untold, notices.fresh(div.name, untold))
  ```

- Rewrite the body of `Notices.fresh` to the same result with fewer branches:

  ```python
          had = {row for row, key in self._rows if f"{who}\t{key}" in self._told}
          return {
              row for row, _ in self._rows if row is not None and row in lines
          } - had
  ```

  The old body kept a row only if it was not `None`, was in `lines` and was not in `had`. The
  new body keeps the same filter and subtracts `had` once instead of testing it per row. The
  set is the same. Keep the `row is not None` test: it narrows `str | None` to `str` for
  basedpyright, which `- {None}` would not.

No caller changes. `garden.py` imports `Notices` and calls
`garden_obsolete.notify_divisions`, and `garden_comms.py` calls `obsolete_receipts`. All three
stay in `garden_obsolete.py`.

### 3. Point the tests at the new module

In `plugin/tests/test_garden_division_notice.py`, replace the `from agent_ops.garden_obsolete
import (...)` block with:

```python
from agent_ops.garden_division_findings import FORGET_AFTER, Observed, identity
from agent_ops.garden_obsolete import Notices, tell_division
```

Change no test body. The file keeps all 15 test functions from `45d82fd`, from
`test_identity_blanks_numbers_and_reads_sprawl_fails` to `test_route_body_names_count`, and
they keep running on the real queue.

### 4. Charter the module in `agent-practice-sprawl.toml`

Insert this block immediately before `[[module]]` / `name = "agent_ops.garden_sprawl_intake"`:

```toml
[[module]]
name = "agent_ops.garden_division_findings"
paths = ["plugin/scripts/agent_ops/garden_division_findings.py"]
tests = ["plugin/tests/test_garden_division_notice.py"]
budget_lines = 776
reason = "Finding identity and the durable division record do not fit garden_obsolete under the file-complexity limit; budget is the measured size, source plus tests, plus 15%."
owns = "Per-division Garden finding identities, last Sprawl fail counts and notice generation, stored in garden/division-findings.json."
capabilities = []
may_import = [
    "agent_ops.divisions",
    "agent_ops.runtime_paths",
]
consumers = ["agent_ops.garden"]
public = ["plugin/scripts/agent_ops/garden_division_findings.py"]
```

In the `agent_ops.garden` module, make two edits:

- In `may_import`, add `"agent_ops.garden_division_findings"` between
  `"agent_ops.garden_determinism"` and `"agent_ops.garden_docs"`.
- In `tests`, add `"plugin/tests/test_garden_division_notice.py"` between
  `"plugin/tests/test_garden.py"` and `"plugin/tests/test_garden_docs.py"`. Most of that file
  tests `tell_division`, `Notices` and `route_body`, which stay in `agent_ops.garden`, so a
  change to `garden_obsolete.py` must select it.

If listing the test under `agent_ops.garden` pushes that module over its `budget_lines` of
1851, stop and ask the lead for a grant in the same approval as the digest below. Do not
drop the test from either module to fit.

`budget_lines = 776` is the measured 221 source lines plus 453 test lines after the review
fixes, times 1.15, rounded up. `paths.py` belongs to `agent_ops.runtime_paths` and
`divisions.py` to `agent_ops.divisions`, which is why those two are the only imports.

The numbered steps above describe the original move. The review fixes then changed the moved
code and its tests, as listed under the behavior section.

## Files the implementer edits

| File | Change |
| --- | --- |
| `plugin/scripts/agent_ops/garden_division_findings.py` | new, step 1 |
| `plugin/scripts/agent_ops/garden_obsolete.py` | step 2 |
| `plugin/tests/test_garden_division_notice.py` | imports only, step 3 |
| `agent-practice-sprawl.toml` | new module and one `may_import` entry, step 4 |

The implementing dispatch needs a scope that allows a new module, such as `--design` or a
build scope naming these four files.

## Approval the split needs

Sprawl reports two `limit-weakening` failures for this charter change, both under one digest:
the new import edge `agent_ops.garden -> agent_ops.garden_division_findings` and the added
`may_import` entry. On the prototype the digest was `76f42533bc87`. The digest depends on the
exact bytes, so read it from the implementer's own `just sprawl` run.

This is an expert-recommended new module split with no new dependency and no new code beyond
one 4-line method. Under `narrow-owner-gate-and-new-modules` and
`b-20261214-0919-81d3`, the division lead plus an independent expert approve it. The owner
does not need to.

## Expected warnings

These Sprawl warnings appeared on the prototype and do not fail the gate:

- `charter-mismatch` for `agent_ops.divisions` and `agent_ops.runtime_paths`, whose
  `consumers` do not list the new module. Adding it to their `consumers` clears them. That is
  optional and changes the approval digest.
- `large-module agent_ops.garden: 2009 source lines (warn above 2000)`.
- `large-module tests.garden: 2146 test lines (warn above 2000)`.
- `module-weight agent_ops.garden: 431 decisions (baseline 424, limit 350)`.

## Prototype evidence

On 2026-12-28 the steps above were applied in a scratch worktree of `45d82fd`, then
discarded. Results:

- lizard sums: `garden_obsolete.py` 46, `garden_division_findings.py` 42, both under 50.
  The prototype used `- {None}` in `Notices.fresh`. The planned body adds one `and`, so
  `garden_obsolete.py` will measure 47.
- File sizes: `garden_obsolete.py` 191 lines, `garden_division_findings.py` 152 lines.
- `uv run pytest -q plugin/tests/test_garden_division_notice.py plugin/tests/test_garden.py`:
  41 passed.
- `just sprawl`: `2 fail, 1062 warn`. Both failures are the `limit-weakening` approval above.
  The `smell-file-complexity` failure is gone.

The prototype listed the test only under the new module. Lint, typecheck and the full
`just ci` were not run on it. The implementer runs them.

## Verification for the implementer

1. `just ci` passes once the lead's approval for the digest is in place. Lint, typecheck and
   all tests pass, including the 15 in `test_garden_division_notice.py`.
2. `just sprawl` shows no `smell-file-complexity` finding for either file.
3. `git log` on the branch still contains `5f6e4be` and `45d82fd`.
4. `agent-ops verify --base c4bf2131a1d5e3948011ae0aea8f4e292de96954 --candidate HEAD --run`
   passes.
