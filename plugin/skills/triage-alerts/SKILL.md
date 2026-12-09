---
name: triage-alerts
description: Use when a garden-digest, failed systemd unit, desktop notification, or nightly review alert arrives in oversee (or before the owner wakes up). Maps each failure to its owning repository, dispatches read-only investigate workers, and assembles a Morning Brief ready for owner approval.
---

# Triage alerts into a Morning Brief (read-only)

Turn overnight failures, `garden-digest` alerts, failed `systemd --user` units, and nightly review flags into a single prioritized Morning Brief inside `oversee` — with root causes and one-line fix options ready when the owner wakes up.

**Hard safety boundary:** Triage is **strictly read-only**. Never edit code, never commit or push, never run `pkexec`, and never restart live services overnight without owner approval.

## 1. Read the digest and gather logs

1. Open the referenced digest file (usually `~/.local/state/agent-ops/garden/<YYYY-MM-DD>.md`) and check `collie walky inbox` for any other overnight alerts.
2. For every failed `systemd --user` unit listed, capture its recent logs:
   ```bash
   journalctl --user -u <unit> -n 60 --no-pager
   ```
3. For any `knowledge-nightly-review` `CHECK` or `REVERT` verdict, read the report under `~/.local/state/knowledge-review/nightly/`.

## 2. Route each failure to its owning repository

Use the `(repo: <path>)` attached by `agent-ops garden`, or resolve it manually:

1. Run `systemctl --user show -p ExecStart,FragmentPath --value <unit>`.
2. Follow symlinks (`readlink -f`) on the script/binary and unit file and walk up to `git rev-parse --show-toplevel`.
3. Fall back to `/mnt/work/projects/machine-configuration-omarchy-main` for host-level services, timers, or desktop config (and `/mnt/work/projects/machine-configuration-common` for shared rules/knowledge).

Group multiple failures that share the same owning repo into a single investigation.

## 3. Dispatch read-only `investigate` workers

For each distinct failing repo (cap at **4 concurrent** workers):

1. Open or reuse a tab in `agent-ops:<project>` (`--no-focus`).
2. Start a read-only worker (`agy` default, or the owner's configured host) briefed with the **`investigate`** skill, the failing unit/test names, and the `journalctl` excerpt.
3. Ask the worker to return **only**: (a) root cause with file/line citations, (b) severity (`high | medium | low`), and (c) a 1-sentence proposed fix.

## 4. Assemble the Morning Brief in `oversee`

Once workers reply (or for trivial failures you already diagnosed from `journalctl`), post one concise numbered **Morning Brief** in `oversee`:

| # | Failure | Owning repo | Root cause | Proposed fix |
| --- | --- | --- | --- | --- |
| 1 | `remote-approval-watch.service` (exit 203) | `machine-configuration-omarchy-main` | Missing binary at `~/.local/bin/remote-approval-watch` | Re-link binary or disable retired timer |

After posting the table, ask which fixes to dispatch using the built-in multiple-choice question tool (`ask_question` in Antigravity / `AskUserQuestion` where available, multi-select when multiple items exist, plus a skip/dismiss option) rather than only asking through plain chat text. Fall back to a one-line prompt (*"Reply with item numbers (e.g. `fix 1 and 3`) to dispatch fixes via fast-path, or `skip` to dismiss."*) only when the host lacks a question tool.
