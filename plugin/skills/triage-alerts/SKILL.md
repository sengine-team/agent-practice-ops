---
name: triage-alerts
description: Use when a garden-digest, failed systemd --user unit, desktop alert, or nightly review alert arrives in oversee (or overnight before the owner wakes up) to run read-only root-cause investigations and assemble a Morning Brief. Do not use to edit code, restart services, run pkexec, or dispatch build fixes (route approved fixes via oversee), or for post-release live feature verification (use maintain-verification-skill).
---

# Triage alerts into a Morning Brief (read-only)

Turn overnight failures, `garden-digest` alerts, failed `systemd --user` units, and nightly review flags into a single prioritized Morning Brief inside `oversee` — with root causes and one-line fix options ready when the owner wakes up.

**Hard safety boundary:** Triage is **strictly read-only**. Never edit code, never commit or push, never run `pkexec`, and never restart live services overnight without owner approval.

## 1. Read the digest and gather logs

1. Open the referenced digest file (usually `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/garden/<YYYY-MM-DD>.md`) and check `collie walky inbox` for any other overnight alerts.
2. For every failed `systemd --user` unit listed, capture its recent logs:
   ```bash
   journalctl --user -u <unit> -n 60 --no-pager
   ```
3. For any `knowledge-nightly-review` `CHECK` or `REVERT` verdict, read the named report in `AGENT_OPS_NIGHTLY_REVIEW_DIR`. The default directory is `${XDG_STATE_HOME:-$HOME/.local/state}/knowledge-review/nightly`.

## 2. Route each failure to its owning repository and tag deployed revision

Use the `(repo: <path>)` attached by `agent-ops garden`, when it names a checkout. If it says `unknown`, trace the unit manually:

1. Run `systemctl --user show -p ExecStart,FragmentPath --value <unit>`.
2. Follow symlinks (`readlink -f`) on the script/binary and unit file and walk up to `git rev-parse --show-toplevel`.
3. For host services, use the checkout set by `AGENT_OPS_HOST_REPO` in the garden process environment. Garden looks for host-provider checkouts alongside it. For shared rules or knowledge, use the owning division’s configured checkout. If ownership is still unknown, flag it in the brief.
4. **Tag the deployed revision (read-only):** Record which revision was actually running when the failure occurred (e.g., installed binary/package `--version` or build metadata, deployment receipt/stamp, or `git -C <repo> rev-parse --short HEAD` / full SHA when running from a traced checkout), and note whether it matches the owning repo's current `master` or is behind/unknown (`deployed_rev: <sha-or-version>`). Keep all captured evidence scoped and de-identified.

Group multiple failures that share the same owning repo into a single investigation.

## 3. Dispatch read-only `investigate` workers

For each distinct failing repo (cap at **4 concurrent** workers):

1. Open a new tab in `<short>:ao` (`<repo>:ao` for standalone repos, or `oversee:ao` for General Staff triage) with `--no-focus`, or dispatch via `agent-ops dispatch <repo> ... --mode investigate`. Never reuse or close an existing tab or pane.
2. Start a read-only worker (`agy` default, or the owner's configured host) briefed with the **`investigate`** skill, the failing unit/test names, the tagged **deployed revision**, and the `journalctl` excerpt.
3. Ask the worker to return **only**: (a) root cause with file/line citations (noting whether it affects the deployed revision and/or current `master`), (b) severity (`high | medium | low`), and (c) a 1-sentence proposed fix.

## 4. Assemble the Morning Brief in `oversee`

Once workers reply (or for trivial failures you already diagnosed from `journalctl`), post one concise numbered **Morning Brief** in `oversee`, tagging every item with its **deployed revision** (and include `deployed_rev: <sha-or-version>` in any alert or `agent-ops brief add` summary):

| # | Failure | Owning repo | Deployed revision | Root cause | Proposed fix |
| --- | --- | --- | --- | --- | --- |
| 1 | `example-sync.service` (exit 203) | `host-settings` | `a1b2c3d` (behind `master`) | Missing binary at `~/.local/bin/example-sync` | Re-link binary or disable retired timer |

After posting the table, ask which fixes to dispatch using the built-in multiple-choice question tool (`ask_question` in Antigravity / `AskUserQuestion` where available, multi-select when multiple items exist, plus a skip/dismiss option) rather than only asking through plain chat text. Fall back to a one-line prompt (*"Reply with item numbers (e.g. `fix 1 and 3`) to dispatch fixes via fast-path, or `skip` to dismiss."*) only when the host lacks a question tool.
