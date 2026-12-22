---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-18
actors: [human, llm]
surfaces: [cli, hook]
---

# Protect verification inputs with exact approval

Hold unapproved writes to build, lint, test, Sprawl, and hook configuration files until the approved unit plan names each exact path.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-18
- **Read when:** planning or auditing a parallel run that touches build, lint, Sprawl, or hook configuration, or merging a single dispatch that touches those files.
- **Search terms:** protected verification inputs, config_writes, agent-ops-guard.toml, scope gate, tick-dispatches, protected-config.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.approve-config-writes` | Declare exact protected paths in a unit plan and freeze them at approval. | human, llm | cli |
| `feat.enforce-protected-writes` | Deny unapproved write tools and shell mutations targeting protected paths. | llm | hook |
| `feat.restore-protected-drift` | Restore unauthorized protected changes using exact Git checkout or restore paths. | human, llm | cli, hook |
| `feat.hold-protected-dispatch` | Hold a single dispatch merge whose diff touches a protected path until a lead releases it. | llm | cli |

## How to get to it

List exact repo-relative paths in the `config_writes` column of a plan's `## Units` table, or under `## Integrator config writes` for integrator-only edits. Add repository-specific globs to the `protected` list in `agent-ops-guard.toml`.

## Driving it

1. Run `agent-ops units init PLAN.md` on a plan whose `config_writes` entries are exact repo-relative paths. Globs and parent traversal fail validation before installing units.
2. When a worker writes a protected file not listed in its unit's `config_writes`, the PreToolUse hook denies both write tools and shell commands naming that path.
3. If a shell command modifies a protected file indirectly, the PostToolUse Git diff holds further writes until the file is restored. The exact forms are `git checkout BASE -- PATH` and `git restore --staged --worktree --source=BASE -- PATH`. A claimed worker can also discard a hook rewrite of a protected file, including one not yet listed as out of scope, with `git checkout HEAD -- PATH` or `git restore --staged --worktree --source=HEAD -- PATH`. That form is allowed only when the HEAD blob for each path matches the claim base, so it cannot copy config from another commit. A checkout of any other revision stays denied.
4. Changing `config_writes` or `## Integrator config writes` in the plan invalidates prior approval and requires owner confirmation.
5. A single `tick-dispatches` merge has no unit `config_writes`. When its diff touches a path `config_guard` denies, it opens a lead `protected-config` hold instead of merging. Each later tick sets that open hold's detail to the denied paths in the current tip before a missing gate brief, an open decision, or a SHA mismatch can leave it stale. When Git cannot list the diff, an open hold keeps its stored detail and the merge stays pending. If no hold exists yet, no hold is written. A lead releases that hold with `agent-ops hold release`. Unit integration still blocks those paths as out of scope unless the unit's `config_writes` names them.

## Gotchas

An unreadable or malformed `agent-ops-guard.toml` fails closed by treating all paths (`**`) as protected. Additive run-policy auto-approval never approves units with `config_writes`.

## Verification

- Commit `0b2ae86` introduced exact approval for protected verification inputs and `agent-ops-guard.toml`.
- Disposable Git and hook replays passed in `plugin/tests/test_scope_gate.py`, `plugin/tests/test_units.py`, `plugin/tests/test_run_policy.py`, and `plugin/tests/test_hosts.py`.
