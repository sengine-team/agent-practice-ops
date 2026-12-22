---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-11
actors: [human, llm]
surfaces: [cli, hook]
---

# Measure token usage and cache efficiency

Parse session transcripts across Claude, Codex, Grok, and Antigravity into normalized per-turn and cumulative token buckets, attribute totals on dispatch and unit completion, and surface grouped cache-efficiency reports and low-cache-hit outliers in `agent-ops usage` and `agent-ops garden`.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Read when:** inspecting token or prompt-cache efficiency, investigating low-cache-hit outliers, running `agent-ops usage`, or extending `agent-ops garden` digests.
- **Search terms:** token usage, cache efficiency, cache_hit_rate, outliers, agent-ops usage, garden digest json, claude, codex, grok, agy.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.parse-multihost-transcripts` | Extract deduplicated per-turn and cumulative token buckets across `claude`, `codex`, `grok`, and `agy` transcripts. | human, llm | cli, hook |
| `feat.usage-cli-report` | Query grouped token and cache-efficiency metrics (`division`, `repo`, `run`, `host`, `model`) in JSON or human summary with configurable outlier thresholds. | human, llm | cli |
| `feat.garden-cache-outliers` | Include token/cache-efficiency tables, per-division sections, JSON output, and low-cache-hit outlier findings in `agent-ops garden`. | human, llm | cli |
| `feat.completion-attribution` | Record attributed token and cache totals when a build dispatch merges cleanly or a parallel run unit passes `units done`. | llm | cli, hook |

## How to get to it

Run `agent-ops usage` for direct telemetry queries or `agent-ops garden --json` for the combined gardening digest. Session bindings and snapshots are captured automatically by `SessionStart` and `Stop` hooks in `agent_ops.hook`, and completion totals are attributed by `dispatch_worktree_merge._finalize_clean_merge` and `cli_parallel.cmd_units_done`.

## Driving it

1. Query recorded sessions over a time window with `agent-ops usage --since 24h` (or `--json`, `--turns`, `--division <name>`, `--repo <name>`, `--run <id>`, `--host claude|codex|grok|agy`, `--model <name>`).
2. Inspect one or more transcript files directly without prior hook state using `agent-ops usage --transcript <path> --json --turns`.
3. Configure the multi-turn outlier threshold in `$XDG_CONFIG_HOME/agent-ops/config.toml` under `[garden]` (`cache_hit_threshold = 0.60`, `cache_hit_min_turns = 2`), via `AGENT_OPS_CACHE_HIT_THRESHOLD`, or per invocation with `--min-cache-hit-rate` and `--min-turns`.
4. Run `agent-ops garden --since 24h --json` (or without `--json` for the human summary and Markdown digests at `garden/latest.md` and `garden/divisions/<name>.md`).

## Gotchas

- Single-turn sessions (`turn_count < min_turns` and `model_calls < min_turns`) are excluded from low-cache-hit outlier alerts so cold-start sessions do not create false positives.
- Optional buckets (`cache_write`, `reasoning`) stay `null` in JSON when a host does not report them (such as `agy`), rather than fabricating zeros.
- Claude streaming chunks sharing a `message.id`, Codex paired `token_usage_record` and `event_msg` `token_count` lines, and Grok duplicate `prompt_id` records are deduplicated so multi-event turns are never double-counted.

## Verification

- Multi-host fixture parsing, deduplication, threshold overrides, hook capture, dispatch clean-merge attribution, parallel unit attribution, `agent-ops usage`, and `agent-ops garden --json` replays pass in `plugin/tests/test_token_usage.py`.
- Fixtures live in `plugin/tests/transcript_fixtures/` covering `claude`, `codex` (current and legacy `event_msg`), `grok`, and `agy`.
