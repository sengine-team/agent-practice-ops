---
kind: plan
status: partial
created: 2026-12-20
last_verified: 2026-12-21
---

# Exact-term Sprawl grants for import exceptions and test modules

<!-- markdownlint-configure-file {"MD013":{"tables":false}} -->

`decisions sprawl-grant` needs one new kind of grant: a grant that names exactly
what it allows. The grant binds a parent commit, a charter blob, the literal
importer paths and a review date. `sprawl_approvals.row_problem` checks every one
of those terms. The new grant covers three cases: an import exception
(`module.<from>.exceptions.<import>`), added test globs (`growth.tests`), and
splitting the reserved `tests` charter.

The plan also needs two other pieces of work. Agent Ops must read a Sprawl config
that sits below the repository root, which this plan calls a sidecar charter. And
the export path must carry each grant's terms to the export check, with
exceptions kept out of `sprawl_exports.edge_lines`.

The owner authorized the owning division lead to grant all three classes with
independent expert review in `b-20261220-1316-2778`. Each grant requires a
parent commit, the charter blob at that commit, literal importer paths, and a
`review_by` date within 90 days. Agent Ops can record and export these grants
once the four implementation units land and the repository remit includes
`exact`.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** changing `decisions sprawl-grant`, `sprawl_approvals.row_problem`,
  `sprawl_exact`, `sprawl_scopes`, `sprawl_exports.edge_lines` or
  `sprawl_repo.charters`; granting a Sprawl import exception, a `growth.tests`
  change or a test-charter split; or making Agent Ops read a Sprawl config below
  the repository root.
- **Search terms:** exact-term grant, edge exception grant, exceptions key,
  growth.tests, module.tests.split, test charter, sidecar charter, sprawl config
  location, sprawl_roots, charter blob, parent commit, importer paths, review
  date, sprawl_exact, Sample Fit, Sample_App, h-20261220-1225-f8ec,
  b-20261220-1228-21df, b-20261220-1455-954e, b-20261220-1316-2778.

## Where this request came from

Handoff h-20261220-1225-f8ec asked for these grants. The work outgrew an
existing-module fix, so build worker d-20261220-1227-cf81 stopped before editing
and filed blocker b-20261220-1228-21df. The four reasons in that brief are the
four parts of this plan.

Two expert briefs, b-20261220-1223-339f and b-20261220-1224-699a, found no
standing route that made these keys delegable. Before the owner ruled, both
experts recommended that the owner or General Staff ratify `f241b49861b6`
and `7967434d0db6` directly. Digest ratification is separate from this plan.

The concrete cases are these:

- Sample Fit needs the import exception
  `module.bust-support-quantized.exceptions.mpx_bust_support.replay`.
- Sample_App keeps its Sprawl charter in a sidecar config below the repository
  root. It wants to move files from `tests` into a new `solver_run` charter.

## How grants work today

A grant is a row in `sprawl-approvals.json`. `sprawl_approvals.row_problem`
accepts a row only when all of the following hold:

- The overseer is the owning division and the verdict is `approve`.
- The scope `kind:target` falls inside the division's `[[sprawl_delegations]]`.
- `sprawl_scopes.target_problem` accepts the target's shape.
- A decision brief and an expert info brief both carry the line `kind:target`.

`sprawl_approvals._grants` then reduces each verified row to the string
`kind:target=division`. `env_pairs` passes those strings to
`sprawl_exports.grant_lines`, which turns them into the
`limit-weakening:<key>=<division>` lines Sprawl reads from
`AGENT_PRACTICE_SPRAWL_APPROVAL_CONTEXT`. An export is checked against the
checkout's real charter. A budget grant, for example, exports only while the new
`budget_lines` stays at or under the granted cap.

That design has four gaps for this request:

1. `target_problem` knows eight kinds. `limit-weakening` accepts only
   `module.<name>.budget_lines-><N>`. No kind can name an exception or a
   `growth.*` key. `_RESERVED_MODULES` blocks the `tests` charter.
2. A row names a scope but no repository state. Once a division holds an
   `edge:a->b` grant, any later checkout of that repository can use it.
3. Only the `kind:target` string reaches the exporters. Any extra row field is
   lost in `_grants` (`sprawl_approvals.py:133`).
4. `sprawl_repo.charters` reads only `<root>/agent-practice-sprawl.toml`
   (`sprawl_repo.py:24`).

## Part 1: the exact-term grant

### The grant has a scope, four terms and the two briefs

A new kind, `exact`, carries one Sprawl key path as its target. The row adds four
terms that today's rows do not have:

```json
{
  "repo": "/srv/projects/sample-fit",
  "overseer": "<division>",
  "kind": "exact",
  "target": "module.bust-support-quantized.exceptions.mpx_bust_support.replay",
  "parent_commit": "<40-hex commit on the default branch>",
  "charter": {"path": "agent-practice-sprawl.toml", "blob": "<40-hex blob at parent_commit>"},
  "importers": ["src/bust_support_quantized/fit.py"],
  "review_by": "2027-02-15",
  "verdict": "approve",
  "decision": "<decision brief>",
  "delegation": "<delegation brief>",
  "expert_opinion": "<info brief>"
}
```

`decisions sprawl-grant` gains the options `--parent`, `--importer` (which may
repeat) and `--review-by`. The command fills in `charter.path` from the resolver
in Part 3, and `charter.blob` from `git rev-parse <parent>:<path>`. A person
never types a blob ID.

`importers` lists the files that may use the grant. For an exception, these are
the files that import `<import>`. For a test split, they are the files that move
out of `tests`. For `growth.tests`, they are the files the added globs
reclassify.

The briefs must quote the whole grant, not only the scope. The decision and
expert briefs must each carry one exact line of this form:

```text
exact:<target> parent=<sha> charter=<path>@<blob> importers=<p1>,<p2> review_by=<date>
```

Importers are sorted and joined with commas. This line replaces the
`kind:target` line that `_supports` checks today, so an expert who approved one
digest cannot be quoted for another.

The lead verifies who performed the independent review before recording the
decision. The decision brief identifies the reviewer and attests that they
are independent of the lead and the work under review. The expert brief
records the review itself. `row_problem` requires the attestation and both
briefs with matching terms. The lead is responsible for verifying the named
reviewer's independence.

### How `row_problem` checks each term

`row_problem` keeps all of today's checks and delegates the `exact` term checks
(`parent_commit`, `charter` blob, `importers`, `review_by <= 90d`) to the new
child module `agent_ops.sprawl_exact`. Each check returns its own refusal
message. "The default branch" means `refs/heads/master` in the main checkout, or
the branch the repository's `agent-verify.toml` names as its integration branch.
The resolver reads the ref, not whatever the main checkout has checked out.

| Term | Check | Refused when |
| --- | --- | --- |
| target | A new `_exact_problem` in `agent_ops.sprawl_exact` (called from `sprawl_scopes`) matches the target against the key shapes in Part 2 and confirms each module name is a charter, or is `tests` for the test shapes. | The key is not a Part 2 shape, or it names an unknown module. |
| `parent_commit` | `git merge-base --is-ancestor <parent> <default branch>`. | The commit is unknown, or it is not on the default branch. |
| `charter` | `git rev-parse <parent>:<path>` equals `blob`, and `path` is the config the Part 3 resolver returns. | The blob differs, or the path is not the repository's Sprawl config. |
| `importers` | Each path is a safe relative path (`sprawl_repo._safe`) that the importing module's globs cover in the charter blob. The file need not exist yet, because an exception is usually needed for new code. | A path is absolute, has `..`, or lies outside the module. |
| `review_by` | An ISO date with `0 <= review_by - today <= 90` days, the same window as `valid_edge_expiry`. | The date is malformed, past, or more than 90 days away. |
| briefs | Both briefs carry the full line above. The decision names the independent reviewer and attests to their independence. | A brief is missing or quotes a different term, or the decision lacks the independence attestation. |

A past `review_by` makes the row grant nothing. Nobody has to delete it.
`evidence_for` drops it the same way it drops any row that fails `row_problem`.

### The terms travel with the grant to the exporter

`_grants` must keep each row's terms, or the exporter cannot check them. It
encodes an `exact` row as its evidence line. `env_pairs` then passes the row to
`exact_keys` in `agent_ops.sprawl_exact`. Other rows keep their existing
builders.

Until that builder exists, an `exact` grant must export nothing.
`sprawl_lines` today returns the grant string unchanged for any kind without a
builder (`sprawl_exports.py:148-150`). Unit 2 adds `exact` to a refuse list
there so a half-shipped feature cannot leak an unchecked line.

### Exports check the worker's charter against its own base

Sprawl compares the checkout's config with the config at the worker's `HEAD`
(`guardrails/config_diff.py`, `head` against `cur`). The export check must
compare the same two states, or it approves a different diff from the one Sprawl
blocks. `exact_keys` exports the key only when all of these hold:

- The checkout's `HEAD` descends from `parent_commit`.
- The charter at the checkout's `HEAD` has the same parsed TOML as the granted
  blob. If the default branch changed the charter after `parent_commit`, the
  grant is stale and the lead records a new one against the newer blob.
- The checkout's parsed config equals the `HEAD` config with exactly the granted
  change applied. The comparison uses the whole parsed TOML, not
  `sprawl_repo.charters`, which returns only `[[module]]` tables and would miss
  other edits.
- For an exception, there is exactly one added entry with that `import`. Sprawl
  keys an exception by `import` alone but compares entries by `(import, from)`
  (`guardrails/splits.py:229-233`). Two entries with the same import and
  different `from` globs would share one key, so the check refuses a second one.
  The entry's `expires` is on or before `review_by`. Its `from` glob, when set,
  matches only the listed importers. In the worker tree, only those importers
  import `<import>`.
- For a test key, the checks in Part 2 hold.

After the worker commits the exception, Sprawl no longer sees a change against
`HEAD` and stops asking for the key. The export is then unused, which is correct.

Offload runs cannot use `exact` exports from the dispatching machine. In remote
mode, `env_pairs` sets `tree = main` (`sprawl_approvals.py:164`), so every check
above would run on the main checkout instead of the worker's tree. `exact_keys`
exports nothing when `remote=True`. A later change could run the check on the
destination host. This plan leaves that out.

If any check fails, the builder exports nothing. Sprawl then blocks the change
in the normal way.

## Part 2: the new delegable keys

These are the only targets `exact` accepts. Each key is written exactly as the
installed Sprawl emits it in `guardrails/splits.py` and
`guardrails/config_diff.py`.

| Key | When Sprawl emits it | Extra export check |
| --- | --- | --- |
| `module.<from>.exceptions.<import>` | One `exceptions` entry is added to module `<from>`. `<import>` is a dotted module, a repo path, a `crate::` path or a package name. | Exactly one entry for that import. Only the listed importers import it. `expires <= review_by`. |
| `module.<from>.exceptions.<import>.expires` | An existing entry gets a later `expires`. | The new date is on or before `review_by`. |
| `growth.tests` | Globs are added to `[growth].tests`. Removed globs are not a weakening, so Sprawl does not emit this key for them. | Evaluating the old and new globs against the worker tree reclassifies exactly the listed files. |
| `module.<child>.budget_lines` and `module.<child>.paths` for a child carved from `tests` | A new charter takes files from `tests`. Sprawl names the keys after the child (`splits.py:203,300,437`). | Every file the child takes was in `tests` at `parent_commit` and is listed in `importers`. The child's globs stay inside the `tests` globs, checked with `sprawl_repo.globs_contained`. It adds no `external` packages, checked with `sprawl_repo.external_clean`. |
| `module.tests.split` | A split of `tests` fails one of Sprawl's split checks: dropped files, a net-positive budget, or a single child (`splits.py:291,330,387-401`). | None. This key is never granted. |

The handoff wrote the exception key as `module.<to>.exceptions.<name>`. Sprawl
files it under the importing module, so this plan uses
`module.<from>.exceptions.<import>`. The Sample Fit key fits that form:
`bust-support-quantized` is the importer and `mpx_bust_support.replay` is the
import.

The handoff also asked for `module.tests.<name>`. Sprawl never emits a key of
that shape. A split that passes Sprawl's checks emits no split key at all, and
the new child emits only `module.<child>.*` keys. The Sample_App move from
`tests` to `solver_run` therefore needs one of two shapes:

- Keep `tests` and carve `solver_run` out of it. The grant then covers
  `module.solver_run.budget_lines` and `module.solver_run.paths`.
- Split `tests` into at least two children that cover all its files. If Sprawl
  verifies the split, no grant is needed.

A one-child replacement of `tests` fails with "split requires at least 2
modules". `module.tests.split` stays with the owner, because granting it would
approve a split that Sprawl has already found unsound.

`growth.tests` reclassifies files across every module, so it is a
repository-wide change. The listed files must be exactly the files whose class
changes. The export refuses if the new globs move any other file.

### Who can grant exact keys

The owner ruling in `b-20261220-1316-2778` covers module import exceptions,
added `growth.tests` globs, and child charters carved from `tests`. It
supersedes the owner-only rule for added `growth.tests` globs in
`b-20261220-1315-1e3a`.

The owning division lead records the decision. An independent expert provides
the evidence brief. Both briefs bind the scope to the same parent commit,
charter blob, literal importer paths, and `review_by` date. The date can be
today through 90 days from today, inclusive. The repository delegation must
include `exact` for the owning division.

The current code drops delegation kinds absent from `sprawl_delegations.KINDS`.
Unit `u4` adds `exact` after the row checks and export checks land. The
failed-split key `module.tests.split` remains outside this remit.

## u1

### Part 3: the sidecar charter location contract

Sample_App runs Sprawl from an app directory below the Git root. Unit `u1`
puts config selection in a dedicated read-only module, `agent_ops.sprawl_repo_config`.
Agent Ops uses that selection for existing grants, module mapping and checks.

`config_path(repo: Path) -> PurePosixPath | None` selects a repo-relative path
from the canonical main checkout. Use `projects_root.main_checkout` to
identify the main checkout when given a linked worktree. Prefer
`agent-practice-sprawl.toml` at the root. When that entry is absent, read the
XDG Agent Ops config and require exactly one `[[sprawl_roots]]` row whose
`repo` matches the resolved main checkout. Its `root`, such as `app`, must
be nonempty and relative, with no `..` component. The selected config must
be a regular file that resolves within the checkout. An invalid root entry,
duplicate match, unreadable config or missing selected file fails closed.

`checkout_config(tree: Path, *, main: Path | None = None) -> Path | None`
maps the selected path into the given tree and checks containment there as
well. When the caller knows the main checkout, pass it explicitly. A worker's
root config cannot override a main-selected sidecar. Agent Ops does not scan
for alternatives. Grant code returns empty charters when there is no usable
config. For committed evidence and the later exact grant, use the selected
relative path in Git blob lookups.

Read the baseline at `.agent-practice-sprawl/baseline.json` beside the
selected config. Evaluate charter globs, including `tests`, relative to the
config directory. When a caller compares against Git diff paths or records
test mappings, prefix the sidecar directory once to get repo-relative paths.
Pass the sidecar root to Sprawl invocations and set
`AGENT_PRACTICE_SPRAWL_APPROVAL_ROOT` to that directory in the worker tree.
The landing integrator continues to use the module-scope interface for its
check root and landing evidence.

Landing scope still uses the approved base commit to establish source and
test scope. Use the same selected config path for the base, first parent
and landing commit. Keep support for the existing legacy root config names
when no canonical config is selected. Preserve every existing scope check:
the diff must touch a file in the approved base scope, and an allowed
registry edit may only add exact test paths to one anchored module's test
list. The landing must add those files, and changes outside the approved
scope still fail. Translate registered test paths back to Git-relative paths
before checking them against the actual additions. A landing cannot switch
config files.

### Resolver charter and exact imports

`agent_ops.sprawl_repo_config` owns one source and public file,
`plugin/scripts/agent_ops/sprawl_repo_config.py`, and one test file,
`plugin/tests/test_sprawl_repo_config.py`. Its public interface is
`config_path`, `checkout_config`, `SPRAWL_TOML`,
`BASELINE_PATH`, `read_toml(path: Path) -> dict[str, object] | None` and
`is_table(value: object) -> TypeGuard[dict[str, object]]`.
It reads config and filesystem metadata and has empty `capabilities` and
`external` lists. Use standard-library `pathlib`, `tomllib` and `typing`.
Its only Agent Ops dependencies are
`agent_ops.projects_root` through `plugin/scripts/agent_ops/projects_root.py`
for `main_checkout`, and `agent_ops.sidecars` through
`plugin/scripts/agent_ops/sidecars.py` for `xdg_path`, using the same
XDG location as `divisions.config_path`. Both imports originate in
`plugin/scripts/agent_ops/sprawl_repo_config.py`. The resolver needs no import
from divisions, approvals or tools. Check TOML value shapes locally.

Declare the following consumer relationships on both sides of each edge.
Every listed source file imports the resolver directly. Existing callers
of the module-mapping and approval interfaces keep those interfaces.

| Consumer | Literal importer paths |
| --- | --- |
| `agent_ops.module_scope` | `plugin/scripts/agent_ops/landing_scope.py`, `plugin/scripts/agent_ops/modules.py`, `plugin/scripts/agent_ops/sprawl_api.py` |
| `agent_ops.prebrief_audit` | `plugin/scripts/agent_ops/prebrief_sources.py` |
| `agent_ops.garden` | `plugin/scripts/agent_ops/garden_repos.py` |
| `agent_ops.garden_sprawl` | `plugin/scripts/agent_ops/garden_sprawl.py`, `plugin/scripts/agent_ops/garden_sprawl_inputs.py` |
| `agent_ops.sprawl_approvals` | `plugin/scripts/agent_ops/sprawl_repo.py`, `plugin/scripts/agent_ops/sprawl_approvals.py`, `plugin/scripts/agent_ops/sprawl_delegations.py`, `plugin/scripts/agent_ops/sprawl_digests.py`, `plugin/scripts/agent_ops/sprawl_exports.py`, `plugin/scripts/agent_ops/sprawl_grant.py` |

Keep charter interpretation, `Charters`, `str_set`, `external_clean` and
grant policy inside approvals. Its eight existing residual importer paths
remain `sprawl_approvals.py`, `sprawl_delegations.py`, `sprawl_digests.py`,
`sprawl_exports.py`, `sprawl_grant.py`, `sprawl_repo.py`,
`sprawl_scopes.py` and `sprawl_splits.py` under `plugin/scripts/agent_ops/`.
Keep the existing tools public targets and baseline as they are.

### Evidence for the resolver implementation

Keep `offload/d-20261221-0307-4deb` at
`8e0d907a17052305218b2c3c213bd34c74227269` for comparison.
The independent review in `b-20261221-0453-5432` found that tree widened the
approval-to-tools residual and introduced four unauthorized module edges.
The resolved dispatch blocker `b-20261221-0458-ace8` records the decision
to revise the plan before implementation.

Have an independent expert review the revised candidate against its exact
parent and charter blobs. Cite the source and test paths, the seven module
pairs in the charter above with their literal production importers and
public targets, the measured budgets, and unchanged residual and baseline
entries. Compare the charter diff relative to the parent and run strict
Sprawl with `--no-update` on the candidate. Run the scoped tests in `u1`
and the full CI gate.

### Resolve two independent u1 findings

- **Sidecar availability.** In `sprawl_repo_config.py` and `modules.py`,
  distinguish a repository with no selected or declared config from one
  with an unusable declaration. Use the existing integration check path
  in `integrate.py` to surface the latter as a failure. Assert through
  `test_sprawl_repo_config.py`, `test_modules.py` and `test_integrate.py`
  that an absent, unreadable or invalid selected sidecar in main, with no
  root charter, cannot make `integrate.default_checks` silently skip
  Sprawl. Preserve the no-config and valid root and sidecar cases.
- **Module scope cap.** The first draft of this unit moved
  `agent_ops.module_scope` from 394 to 461 nonblank lines, including owned
  tests, against a cap of 395. Measure the revised ownership and fit the
  cap while keeping the landing checks and their tests. If that cannot
  fit, submit the measured cap and the exact
  `limit-weakening:module.agent_ops.module_scope.budget_lines-><N>`
  separately. That draft's keys carry no cap permission. Keep the
  existing approvals-to-tools residual and the baseline byte-identical.

### Authority and installed proof for u1

The verified ordinary `new-module` and `edge` remits in
`b-20261214-0919-81d3` and `b-20261213-2136-2d1b` remain effective within
their terms. The December 13 edge remit names existing endpoints. The
validator's prospective-endpoint support establishes technical eligibility
only. Leave authority to grant all seven edges to or from the unlanded
resolver unresolved. Before recording any of those grants, the lead must cite
an affirmative applicable later owner ruling or obtain a separate authority
decision that covers prospective endpoints, then verify the repository's
code-checked delegations. Record the independent review and decision for
the resolver
`new-module:agent_ops.sprawl_repo_config` and each of the seven exact
`edge:<source>-><target>` pairs. Request a decision from the applicable
authority for any uncovered scope, separately measured cap increase or
non-preapproved live install. The December 20 `exact` remit covers import
exceptions, added test globs and carved test children. It supplies no
ordinary edge authority or review date for u1.

Keep docs hold `mh-20261221-0534-1676` open for review of the revised plan
bytes. Keep u1 hold `mh-20261221-0510-55dc` open for the separate lead
decision after implementation gates pass.

Then refresh the u1 evidence against the actual integration parent and the
corrected candidate. Record the reviewed new-module decision before edges
if the validator still requires it. Run the u1 scoped tests, parent-relative
strict Sprawl with `--no-update` and full CI through the normal gate. Send
the receipt and evidence to the lead for a separate hold decision.

## Part 4: the exceptions path in `edge_lines`

`edge_lines` exports only edges whose two ends are both charters. It widens
`may_import` and `consumers` and adds residual and baseline keys. An exception is
a different shape. It adds an `exceptions` entry to the importing module and
leaves both allowlists alone. So `edge_lines` must not handle it.

Exact-term exception grants go through `exact_keys` in Part 1, not through
`edge_lines`.

`edge_lines` changes in only one way. When an `edge:<from>-><to>` grant and an
`exact` exception grant for the same `<from>` both apply, the edge grant must not
export `baseline:edges/...` keys for the importer paths the exception already
covers. Otherwise one import would carry two approvals that expire at different
times, because the exception has a review date and the baseline edge does not.
`grant_lines` passes the set of exception-covered `(from, path)` pairs into
`edge_lines`, the same way it passes edge targets to `_new_module_keys` today.

## Units

Three parts of an earlier design were dropped and are not built: a protected
integrator account, scope evidence bound to one candidate for ordinary
new-module and edge grants with its exporter, and the `agent_ops.scoped_gate`
module. Ordinary grants still use the existing, broader builders. Any of these
would be a separate later step.

Land [u1](#u1) before the following units so they can resolve the real charter
path.
Before dispatching `u2`, verify that `u1` has landed and record the separate
`new-module:agent_ops.sprawl_approvals->agent_ops.sprawl_exact` grant with
independent expert review. Include its evidence in the `u2` dispatch. The
table records dependencies between build units. Land `u3` after `u2`, then
land `u4` to enable the remit.

The table lists current charters. Unit `u1` adds the resolver charter. Units
`u2` and `u3` also use the new `agent_ops.sprawl_exact` charter defined below.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| u1 | Config resolver | agent_ops.sprawl_approvals, agent_ops.adhoc_prompt, agent_ops.garden_sprawl_intake, agent_ops.module_scope, agent_ops.prebrief_audit, agent_ops.garden, agent_ops.garden_sprawl, agent_ops.landing, agent_ops.projects_root, agent_ops.sidecars | | yes | `just test plugin/tests/test_sprawl_repo_config.py plugin/tests/test_consolidate_keys.py plugin/tests/test_modules.py plugin/tests/test_scope_gate.py plugin/tests/test_integrate.py plugin/tests/test_prebrief_audit.py plugin/tests/test_sprawl_grant.py plugin/tests/test_sprawl_approvals.py plugin/tests/test_garden_sprawl.py plugin/tests/test_garden_recurrence.py plugin/tests/test_authority.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_chat.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_garden.py plugin/tests/test_garden_determinism.py plugin/tests/test_garden_digest_order.py plugin/tests/test_garden_docs.py plugin/tests/test_garden_escalate.py plugin/tests/test_garden_escalate_skips.py plugin/tests/test_garden_guardrails.py plugin/tests/test_garden_inbox.py plugin/tests/test_garden_outcomes.py plugin/tests/test_garden_repos_budget.py plugin/tests/test_garden_usage_signals.py plugin/tests/test_guards.py plugin/tests/test_inbox_cutover.py plugin/tests/test_interactive.py plugin/tests/test_message_receipts.py plugin/tests/test_offload.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_skeleton_stall.py plugin/tests/test_token_usage.py plugin/tests/test_dispatch_scope.py plugin/tests/test_garden_proposals.py plugin/tests/test_plan_reports.py plugin/tests/test_sprawl_exact.py plugin/tests/test_sprawl_joint.py plugin/tests/test_sprawl_sidecar.py && just ci` |
| u2 | Exact grant row and checks | agent_ops.sprawl_approvals | u1 | no | `just test plugin/tests/test_sprawl_exact.py plugin/tests/test_sprawl_joint.py plugin/tests/test_sprawl_sidecar.py && just ci` |
| u3 | Exact exports | agent_ops.sprawl_approvals | u2 | no | `just test plugin/tests/test_sprawl_exact.py plugin/tests/test_sprawl_joint.py plugin/tests/test_sprawl_sidecar.py && just ci` |
| u4 | Remit wiring | agent_ops.sprawl_approvals, agent_ops.review_backpressure | u3 | no | `just test plugin/tests/test_division_status_cache.py plugin/tests/test_queue_parallel.py plugin/tests/test_review_backpressure.py plugin/tests/test_sprawl_exact.py plugin/tests/test_sprawl_joint.py plugin/tests/test_sprawl_sidecar.py && just ci` |

1. **Config resolver.** Build with `--design`. Add the
   `agent_ops.sprawl_repo_config` charter and `[[sprawl_roots]]`, then move
   the Part 3 callers to the direct interface. This makes Sample_App's
   charter visible to the grants that exist today.
2. **Exact grant row and checks (in `agent_ops.sprawl_exact`).** Carve new child
   module `agent_ops.sprawl_exact` under Sprawl scope
   `new-module:agent_ops.sprawl_approvals->agent_ops.sprawl_exact` with its
   charter entry (`public`, `consumers`, `tests`). Add the `exact` kind,
   `_exact_problem`, the four term checks (`parent_commit`, `charter` blob,
   `importers`, `review_by <= 90d`) delegated from `row_problem`, the full-line
   brief check, the new `sprawl-grant` options, and the refuse-list entry that
   keeps `exact` from exporting.
3. **Exact exports (in `agent_ops.sprawl_exact`).** Extend the verified row
   path and add `exact_keys` in `agent_ops.sprawl_exact` with the Part 1
   and Part 2 checks and the remote refusal, and add the `edge_lines` exclusion.
4. **Remit wiring.** Add `exact` to `sprawl_delegations.KINDS` and to `_KINDS` in
   `review_backpressure_io.py`. Use `10414f84` as a reference patch.
   Adapt it to the landed u3 tip and update its test expecting refusal
   when the term checks are absent. By this point,
   `u2` and `u3` supply the required validators and exporters. Recheck the
   ordinary exports at u2, u3 and u4. Remit wiring enables
   only the three exact-term cases in Part 2.

## Tests each unit must pass

Each unit ships with tests in `plugin/tests/` and passes `just ci`.

- **Resolver:** a repository with only `app/agent-practice-sprawl.toml` and a
  `[[sprawl_roots]]` row with `root = "app"` returns its charters, and its globs
  resolve under `app/`. Without the row it returns `{}`. A `root` with `..` or
  an absolute path is refused. A budget grant for a sidecar module verifies and
  exports. Cover root precedence, worktree-only config files, duplicate
  roots, missing selected files and escaping symlinks in the dedicated
  resolver tests. Put caller regressions in the existing files in the
  `u1` check. Keep their current charter ownership, including tests
  currently outside any named module. Cover sidecar test registration and
  reject config switches and out-of-scope landing edits.
- **Row checks:** one test per term in the table in Part 1. Each test changes
  one term and asserts the exact refusal message: a parent off the default
  branch, a wrong blob, an importer outside the module, a `review_by` 91 days
  away, and a brief that quotes a different blob. An importer that does not exist
  yet is accepted.
- **Expiry:** a row whose `review_by` has passed grants nothing, and its key
  stops exporting.
- **Half-shipped:** exercise the export refuse list directly after `u2`.
  An `exact` scope reaching that path exports no line before `u3` supplies
  its builder.
- **Exception exports:** the Sample Fit exception exports
  `limit-weakening:module.bust-support-quantized.exceptions.mpx_bust_support.replay=<division>`
  only when the checkout descends from the parent and adds only that entry.
  Each of these exports nothing: a second added exception, a second entry with
  the same import and a different `from`, a later `expires`, an extra importer,
  and a charter that changed on the default branch after the parent.
- **Remote:** `env_pairs(..., remote=True)` exports no `exact` line.
- **Test keys:** the Sample_App carve of `solver_run` out of `tests` exports
  `module.solver_run.budget_lines` and `module.solver_run.paths` only when the
  child takes listed files that were in `tests` at the parent. A two-child split
  that Sprawl verifies needs no grant. `growth.tests` with only removed globs
  needs no grant. With added globs, it exports only when the reclassified files
  equal the listed files.
- **Delegated authority:** after `u4`, verify that the owning lead can record
  each of the three grant classes with a repository delegation for `exact`
  and matching independent expert evidence. Repeat with a non-owning division,
  a missing or mismatched remit, a missing expert brief, a missing independence
  attestation, and each missing or invalid term. Check that each refusal writes
  no grant and that an equivalent hand-written row exports no key. In the lead
  review, verify that a reviewer who worked on the change cannot supply the
  independent evidence.
- **End to end:** run `decisions sprawl-grant --kind exact ...` in a disposable
  home against a fixture repository, then confirm that Sprawl's check passes in
  a worker checkout with that context and fails without it.

## Complexity budget

This amendment changes only the plan. The implementation proposes two modules,
one config table (`[[sprawl_roots]]`), and one grant row kind (`exact`).

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 2 | 2 | 0 | Read-only `agent_ops.sprawl_repo_config` in `u1` and the separate `agent_ops.sprawl_exact` child in `u2`. |
| New external services or daemons | 0 | 0 | 0 | Checks run in existing Agent Ops commands. |
| New protocols or wire formats | 0 | 0 | 0 | The `exact` row and brief line extend existing formats. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Callers use the resolver and export builder directly. |
| New lines in this amendment | 0 | 0 | 0 | Documentation only. Units `u2` and `u3` estimate 200 to 250 source lines and about 200 test lines in `agent_ops.sprawl_exact`. |

### Module line budgets for u1

Sprawl's read-only `measure --json` counted these lines at the dispatch
base `60a3a56` and at the preserved offload tip. The offload numbers show
what the earlier implementation cost. Measure the revised candidate again
before review. Its resolver cap of 160 covers the 73-line selection and TOML
portion of the offload file plus up to 87 lines for the dedicated tests
and any source adjustments.

| Module | Dispatch base | Offload tip | Charter budget |
| --- | ---: | ---: | ---: |
| `agent_ops.sprawl_repo_config` | Absent | Unchartered | 160 proposed |
| `agent_ops.sprawl_approvals` | 1,875 | 2,022 | 1,700 |
| `agent_ops.module_scope` | 394 | 438 | 395 |
| `agent_ops.prebrief_audit` | 1,107 | 1,116 | 971 |
| `agent_ops.garden` | 2,414 | 2,417 | 1,851 |
| `agent_ops.garden_sprawl` | 519 | 528 | 458 |
| `agent_ops.landing` | 1,118 | 1,123 | 1,023 |
| `agent_ops.projects_root` | 140 | 140 | 141 |
| `agent_ops.sidecars` | 220 | 220 | 220 |

Keep compliant modules within their existing caps and contain growth
in modules already over budget. Fit the changes by moving shared path
selection into the resolver and keeping caller edits narrow. If a touched
module needs more room, bring the measured candidate and exact budget
change to the lead under the normal review and grant process.

## Library search

not needed: the checks are git ref lookups, blob comparisons and parsed TOML
equality, all done with `git` and `tomllib`, which Agent Ops already uses.

## Module boundaries and charter for `agent_ops.sprawl_exact`

A read-only `agent-practice-sprawl measure --json` at `9ac5ee2` measured
`agent_ops.sprawl_approvals` at 1,875 lines against a 1,700-line budget. Sprawl
raised `redesign-due` on 2026-12-14 and 2026-12-18. Option A of
`b-20261220-1455-954e` places the exact-term logic in the new child module
`agent_ops.sprawl_exact` with no increase to the parent budget. Measure
`agent_ops.sprawl_approvals` before and after each of `u2` and `u3` without
writing the baseline. Move enough logic into the child to offset all new
lines in the parent before either unit lands.

- **Sprawl scope:** `new-module:agent_ops.sprawl_approvals->agent_ops.sprawl_exact`
- **Owns:** `_exact_problem`, the four term checks (`parent_commit`, `charter`
  blob, `importers`, `review_by <= 90d`), and `exact_keys`.
- **Charter entry (`agent-practice-sprawl.toml`):**
  - `name = "agent_ops.sprawl_exact"`
  - `paths = ["plugin/scripts/agent_ops/sprawl_exact.py"]`
  - `public`: `_exact_problem`, the exact-term row validator, and `exact_keys`
  - `consumers = ["agent_ops.sprawl_approvals"]`
  - `tests = ["plugin/tests/test_sprawl_exact.py"]`

Unit `u1` lands the resolver on `master` first. Units
`u2` and `u3` then build with `--design` against this plan and the separate
`new-module:agent_ops.sprawl_approvals->agent_ops.sprawl_exact` grant.
Keep thin delegation hooks in `sprawl_scopes`, `sprawl_approvals` and
`sprawl_exports`. Unit `u4` touches `sprawl_delegations` and
`review_backpressure_io`. No third-party dependency is added.

Agent Ops runs Sprawl only on the Agent Ops repository. Sample Fit and Sample_App
need no charter change from this plan. Their grants can be recorded after `u4`
ships and the owning division has an applicable repository delegation.
