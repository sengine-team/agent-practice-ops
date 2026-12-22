---
kind: architecture
status: built
date: 2026-12-13
last_verified: 2026-12-13
---

# How Ops uses the rest of the Agent Practice suite

Agent Practice Ops launches and watches agent work. It does that by calling the other Agent Practice tools, and by leaving each of those tools in charge of its own gate.

## Agent Index

- **Kind:** architecture
- **Status:** built
- **Last verified:** 2026-12-13
- **Read when:** tracing a dispatch, a leader start, a garden pass, or a suite health check across Ops and its sibling tools.
- **Search terms:** Herdr, workspace prefix, tab label, quota-select, strength, effort, exclude, folder trust, wait-for-cpu, PreToolUse, Sprawl, Docs, suite-doctor.

## Herdr workspaces and tab labels

Ops starts standing leaders and workers in Herdr. General Staff lives in the workspace labeled `oversee`. A division leader lives in `<prefix>:ovr`. Ephemeral workers live in `<prefix>:ao`. General Staff workers use `oversee:ao`.

The prefix is the division's `workspace_prefix` when that key is set, otherwise the division `short` tag. Configured prefixes such as `std-ebooks` stay within ten characters as a convention so the Herdr sidebar can show the full prefix. Code does not length-check the prefix. Every tab and pane Ops creates is labelled `<workspace label>` when it is the sole or primary tab, and `<workspace label>-<suffix>` when another tab shares the workspace (for example, `books:ao-workshop-epubcheck` for a dispatched worker, `repo:ao-a` for a run unit, or `books:ovr-int-api-design` for an `--interactive` tab). `agent-ops relabel` previews renames in dry-run mode and renames existing tabs and panes in place with `--apply` without closing anything; `agent-ops oversee --focus` and `agent-ops layout` apply it automatically.

Leader agent names use `ovr-<slug>` and worker agent names use `ao-<stem>-<hex>` or `ar-<hex>-<unit>`, all within Herdr's 32-character agent-name limit. Legacy labels such as `ovr:<short>`, `int:<slug>`, `ao:<slug>`, and `agent-ops:<repo>` remain recognized during cleanup, rotation, and relabelling.

## Quota-select strength, effort, and exclude routing

When a launch omits `--kind`, Ops asks `agent-practice-quota-select pick --task <task>`. Dispatch and pipeline forward `--strength` and `--effort` when set. Use `dispatch --strength light` to request the lower-cost model tier. Dispatch also accepts the legacy name `fast` and sends `fast` to quota-select for either spelling. The other tiers are `balanced`, `max`, and `frontier`. The effort levels are `low`, `medium`, `high`, and `xhigh`. If an older quota-select rejects the flags, Ops retries without them.

An explicit `--kind` skips the pick. An explicit `--model` keeps the picked host and replaces the model. If quota-select is missing or returns no usable host, Ops falls back to the running overseer engine, then to a role default (`agy` for most launches, `claude` for `agent-ops spawn`).

While `worker-codex-until` is still in the future, unpinned workers stay on Codex, `--strength` and `--effort` do not change that host, and Codex hook-review fallback is off. After that pin expires, a temporary `agent-quota` override, when that command is installed, wins before the pick and also turns hook-review fallback off. After the pin expires, Codex hook-trust fallback runs only when `--model` is omitted and no override won: if a Codex session would stop at hook review, Ops calls `pick_via_quota(..., exclude=("codex",))` and starts the next scored host that is not skipped. If quota-select returns no non-Codex host, that fallback starts Claude.

## Claude and Codex folder-trust pre-approval

Before a Claude or Codex worker starts, dispatch writes workspace trust for the launch directory. Claude gets `hasTrustDialogAccepted: true` under that resolved path in `~/.claude.json`, or `$CLAUDE_CONFIG_DIR/.claude.json` when that variable is set. Codex gets `trust_level = "trusted"` in `~/.codex/config.toml`, or `$CODEX_HOME/config.toml`.

The write is locked, atomic, and idempotent. An already-trusted path is left unchanged. A missing config file is created when the parent directory is writable. An unreadable or invalid config is skipped rather than guessed. Grok and Antigravity still use the visible-screen trust confirmation in verified startup. Pre-approval does not answer hook review, login, or other non-trust dialogs.

## Builds PreToolUse and wait-for-cpu

Agent Practice Builds installs its own PreToolUse hook. That hook is not an Ops hook. When a justfile in the working tree defines `test`, `ci`, or `check`, the Builds hook denies a raw suite command such as `pytest`. It tells the agent to run `just test` or `just ci`, and to prefix a targeted run with `wait-for-cpu`. A justfile that marks the pytest recipe with `# agent-practice-builds: pytest` also gets a reminder to use that recipe.

Ops cooperates with that rule. Build-worker briefs tell the worker to run `wait-for-cpu` before heavy `just ci` when parallel builds may be active and the command is on `PATH`. Build-role host permissions allow `wait-for-cpu`. Repos that follow the Builds justfile pattern make `test`, `typecheck`, `check`, and `ci` depend on `_wait-cpu`, which runs `wait-for-cpu` when that command is on `PATH`.

Ops still does not run the repository gate itself. The worker runs the repo's `just ci`, or the repo tests when no `ci` recipe exists.

## Sprawl and Docs hooks

Garden is the Ops reader for those gates. On a repo with `agent-practice-sprawl.toml`, garden runs `agent-practice-sprawl check --no-update` and reports a finding when the fail count is above zero. On a repo with `agent-practice-docs.toml`, garden runs `agent-practice-docs check --strict` and reports a failed check.

`agent-ops check-worker` is the pre-brief audit. When Sprawl config is present, it runs `agent-practice-sprawl check --no-update --format json` and fails on Sprawl fail rows. Stop can run the same audit before an automatic completion brief, but only after an opt-in marker or `AGENT_OPS_PREBRIEF_AUDIT`.

Standing leaders may not rewrite the Sprawl baseline in the main checkout. Isolation tells that desk to use `agent-practice-sprawl check --no-update`. Dispatched workers receive any recorded Sprawl approval grants in `AGENT_PRACTICE_SPRAWL_APPROVAL_CONTEXT`. Those grants do not skip the check. They only let an approved budget or redesign decision pass the Sprawl approval path.

This repository's own `just ci` includes `agent-practice-docs check --strict` and `agent-practice-sprawl check --strict --no-update`. A worker in this repo still has to pass that gate.

## Suite-doctor

`suite-doctor.sh` lives in Agent Practice Suite, not in this repository. It checks host plugin registries for Claude, Codex, Grok, and Antigravity, staged hashes under `$XDG_DATA_HOME/agent-practices`, broken symlinks, and `agy plugin validate --strict`. `./install-suite.sh --verify` runs the doctor after a suite install.

Ops install registers Agent Ops with each selected host and writes a committed snapshot under `$XDG_DATA_HOME/agent-practices/host-providers/agent-practice-ops/<sha>`. Suite-doctor is the suite-wide health check for that installed state. Ops does not replace it, and garden does not call it.

## Related records

- [Bounded leader context](bounded-leader-context.md)
- [What Ops does not do](ops-non-goals.md)
- [Codex worker selection](../features/codex-worker-selection.md)
- [Grok startup and dispatch](../features/grok-startup-and-dispatch.md)
- [Folder-trust pre-approval](../features/folder-trust-preapproval.md)
- [Pre-brief audit](../features/prebrief-audit.md)
