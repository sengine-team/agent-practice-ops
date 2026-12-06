---
kind: plan
status: active
created: 2026-12-03
last_verified: 2026-12-03
---

# Extract Agent Runs into its own repository

> **For agentic workers:** Use superpowers:executing-plans. Stop for owner approval before switching any machine over. Push only when the owner asks.

## Agent Index

- **Kind:** plan
- **Status:** active
- **Read when:** extracting, verifying, or switching over Agent Runs.
- **Search terms:** Agent Practice Runs, phase 2b, subtree split, hook approval, host-providers, migration, rollback.

## Goal

Move Agent Runs from agent-plugins into sengine-team/agent-practice-runs with its plugin history, checks, and open remote-workers request. This implements [roadmap phase 2b](https://github.com/sengine-team/agent-practice-building/blob/466817fb37bc60c79d50cd083b08bf9776e45119/docs/superpowers/plans/2026-12-02-what-to-build-next.md#phase-2b-move-agent-runs-into-its-own-repository).

## Architecture

Keep the extracted plugin under `plugin/` and the developer gate, marketplace, and installer at the repository root. Install from a committed snapshot under `~/.local/share/agent-practices/host-providers/agent-practice-runs/`. The installed plugin continues to own run records, commands, and hooks.

## Tech Stack

Git subtree, Python 3.13 and uv for development, Bash for installation, just, Agent Practice Docs, and Agent Practice Sprawl. The runtime stays on the Python standard library.

## Global Constraints

- Keep the `agent-runs` plugin ID, all three skill names, commands, state path, and twelve observe defaults.
- Keep the seven Python charters and hook charter, their limits and import rules, and the matching baseline. Carry the existing ceiling decision and its 2026-12-24 deadline. The source config no longer has a live exception after the split. A check must substantiate that the moved modules fit.
- Copy the remote-workers request now. Add the machine table and the five phase 2 fixes in later work.
- Keep the original provider available until the new one passes on every enrolled host.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 6 | 0 | 0 | Existing modules move intact. |
| New external services or daemons | 0 | 0 | 0 | |
| New protocols or wire formats | 0 | 0 | 0 | |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines | 200 | 130 | 0 | New installer and CI recipes, plus the test path adjustment. |

## Library search

Not needed: the existing Git subtree command preserves file history. The family marketplaces and the rendered Grok hook installer supply the host registration patterns. uv and the existing tools cover CI. The move needs no new runtime library.

## Review Focus

- Compare the source subtree tree ID to the split tip and the destination's first `plugin/` tree.
- Verify the relocated tests still load the same 120-second pytest timeout and plugin.
- Use paths containing spaces in a scratch install. Exercise both marketplaces and the Grok hook rewrite without writing live host config.
- Repeat the snapshot install in scratch and check that a conflicting command or marketplace path produces a clear stop or uses the same provider.
- Inspect the baseline after moving path keys. Keep module-scoped keys and reject any new Sprawl failure.

## Local preparation

- [ ] Record the commit hash of clean source master and run its registered component command, `uv run --locked pytest -q marketplace/plugins/agent-runs/tests`. Source at `9de24aa` yielded 561 passed, 0 failed, 0 skipped. Check `agent-runs list` for the switchover precondition.
- [ ] Clone the empty destination. Save this plan and run `agent-practice-sprawl plan-lint --root .`. Use `--all` as well for an empty clone with no comparison branch.
- [ ] In a scratch clone of agent-plugins, run `git subtree split --prefix=marketplace/plugins/agent-runs <recorded-source-commit>`. Verify the split tree, bring the split history into the destination, and commit a move of the whole tree into `plugin/`. Confirm `git log --follow -- plugin/README.md` crosses the move.
- [ ] Add root Claude and Codex marketplace manifests, `install.sh`, and `justfile`. The installer uses a Git snapshot and links `agent-runs` into the user's local bin. Grok uses the imported plain installer and its JSON. Test installer routing and hook rewriting in scratch. Reserve live approval and hooks for switchover.
- [ ] Build the root uv gate from the source dependency requirements and lock. Update `plugin/pyproject.toml`, `plugin/python-conventions.toml`, and the root reference in the timeout test. Run the same plugin suite and require 561 passed, 0 failed, 0 skipped.
- [ ] Copy ADR 0002, the agent_runs redesign plan, and the feature request. The broader Sprawl core plan remains in agent-plugins. Link the imported documents from the repository overview. Add `AGENT-PRACTICE-DOCS.md`, `agent-practice-docs.toml`, and `agent-practice-sprawl.toml`. Translate the Sprawl paths and the matching baseline keys from the old marketplace prefix to `plugin/`. Reindex and run `agent-practice-docs check --strict`.
- [ ] Commit local preparation in small steps. From this checkout, run `just ci` and `agent-practice-sprawl check --strict`. Require zero failures. Ask the owner before changing any installed copy.

## Switch over after approval

- [ ] Check that there are no active or paused runs on the machine. Ask the owner to end any that remain. Identify installed hosts with `claude plugin list`, Codex's plugin table, and Grok's hook JSON. On each machine install the committed snapshot for those hosts and retain the old copy until the new provider is configured. Save Grok’s hook file before rewriting it. The owner answers Codex’s new hook approvals. Remove the old copy after registration and before the live test.
- [ ] Test each installed host with `agent-runs start 10m "move check"`, then make one more tool call to bind the run. Require a `declare` event from `agent-runs events --since 10m` and an `end` event after `agent-runs end <id>`. Confirm the new provider is the only one enabled before the next machine.
- [ ] Verify that the existing Sprawl Audit and Overnight Work skills use `agent-runs` on PATH on a new-only machine. Remove the old plugin and its derived marketplace, renderer, checks, and references from agent-plugins only after all four machines pass. Keep the historical plans, ADRs, and handoffs. Run the agent-plugins CI gate and the roadmap's reference scan.
- [ ] Complete by 2026-12-24 or obtain the owner's renewal.

## Rollback

Before source cleanup, reinstall from agent-plugins-local, restore the saved Grok hook file, have the owner approve the old Codex hooks again, and remove the new provider. Both providers use the same state directory.
