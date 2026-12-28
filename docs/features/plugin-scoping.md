---
kind: feature
status: active
date: 2026-12-12
last_verified: 2026-12-12
actors: [human, llm]
surfaces: [cli]
---

# Scope Claude and Codex plugins for a dispatch

Give a local Claude or Codex worker a small, stable plugin catalog. The catalog comes from a coarse capability profile,
not from a unique plugin list per repository.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-12
- **Read when:** dispatching a Claude or Codex worker, or checking why a worker session is missing a plugin.
- **Search terms:** plugin scoping, capability profile, --profile, enabledPlugins, Codex -c, dispatch.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.select-dispatch-profile` | Derive or override the worker capability profile. | human, llm | cli |
| `feat.scope-claude-plugins` | Pass a Claude `--settings` file that turns dropped plugins off. | llm | cli |
| `feat.scope-codex-plugins` | Pass Codex `-c plugins.<id>.enabled=false` overrides for dropped plugins. | llm | cli |

## How to get to it

Run `agent-ops dispatch` for a local Claude or Codex worker. Omit `--profile` to derive the profile from `--mode` and
the repository fingerprint. Pass `--profile NAME` or `--profile full` to override that choice.

## Driving it

1. Dispatch a local build, investigation, review, garden, or release worker.
2. Confirm the launch keeps the host's existing auth, folder trust, and session history. Dispatch does not switch
   `HOME`, `CLAUDE_CONFIG_DIR`, or `CODEX_HOME`.
3. For Claude, confirm the start command includes `--settings` and that the file sets every dropped plugin to `false`,
   including live builtins that `claude plugin list --json` reports as enabled.
4. For Codex, confirm the start command includes unquoted `-c plugins.<id>.enabled=false` overrides for dropped plugins,
   including cache-only remotes under `$CODEX_HOME/plugins/cache`.
5. Pass `--profile full` to leave the installed catalog unchanged.
6. Dispatch a Grok or Agy worker and confirm those hosts receive no plugin-scope flags.
7. If Codex falls back to Claude, confirm the Claude start command is scoped for Claude rather than carrying Codex `-c`
   flags.

## Profiles

| Profile | When dispatch chooses it |
| --- | --- |
| `investigate` | `--mode investigate` or `--mode review` |
| `release` | `--mode release` |
| `python-build` | `--mode build` in a Python repository |
| `rust-build` | `--mode build` in a Rust repository |
| `cpp-build` | `--mode build` in a C or C++ repository |
| `web-build` | `--mode build` in a repository with `package.json` |
| `docs-only` | `--mode garden`, or `--mode build` in a docs-only repository |
| `full` | only when `--profile full` is passed |

The fingerprint is the same file check dispatch already uses for workload estimates: `Cargo.toml`, then `CMakeLists.txt`
or `meson.build`, then `package.json`, then `pyproject.toml`, otherwise docs.

## Gotchas

A remote `--machine` launch leaves the catalog unscoped, because the settings file and plugin IDs belong to the launch
host. An explicit Claude `--settings` flag, or an explicit Codex `-c plugins.` override, also leaves that host unscoped.
Grok and Agy stay untouched until those hosts gain native session flags.

Claude's keep-set starts from `settings.json` and `plugins/installed_plugins.json`, then merges enabled plugins from
`claude plugin list --json` when `CLAUDE_CONFIG_DIR` is unset or is the default Claude home. A failed or non-list live
Claude plugin list fails the dispatch when that merge is required. Runner children get a closed stdin, so `claude plugin
list` cannot block under a pipe runner. Codex's keep-set starts from `$CODEX_HOME/plugins/cache`, then applies
`[plugins]` in `config.toml`. Catalog homes follow the launch environment merged with the process environment. A missing
catalog file leaves that host unscoped. An existing catalog file that cannot be read or parsed fails the dispatch.
Claude settings files are written under `AGENT_OPS_STATE_DIR` when that variable is set, otherwise under the Agent Ops
state directory.

If a Codex fallback reopens a pane and scoping then fails, dispatch closes that replacement pane. Cleanup ages
`plugin-scope/<dispatch-id>-claude.json` with the other prompt files.

## Verification

Isolated catalog and command-generation replays live in `plugin/tests/test_plugin_scope.py`. Live Claude and Codex
launches are Unrun (external side-effect).
