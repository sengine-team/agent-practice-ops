---
kind: plan
status: draft
created: 2026-12-18
last_verified: 2026-12-18
---

# Report agent sign-in state across hosts without touching credentials

Add `agent-ops auth status`, an on-demand matrix of Codex, Claude, Antigravity and Grok sign-in state on each configured host, and a daily check that warns before a known session expires. Every probe is read-only, prints no secret or identifier, and reaches other hosts only over an SSH master that is already open. This plan covers handoffs `h-20261218-1244-2496` and `h-20261218-1242-546c`; implementation is a separate task.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** implementing or changing agent auth status, its provider adapters, or the daily sign-in warning.
- **Search terms:** auth status, login audit, sign-in required, token expiry, Antigravity token, Grok auth.json, Codex login status, Claude auth status, expiry warning.

## What the audits found

Brief `b-20261218-1244-4bb6` ran read-only CLI status on 2026-12-18. Main, basement and legion reported Codex and Claude authenticated. Asus reported `login_required` for both. All four hosts were reached through existing SSH control sockets. Antigravity and Grok had no verified read-only adapter, so their state on every host was unknown. Antigravity is installed on basement but its sign-in was not verified, and it is absent on asus.

Brief `b-20261218-1247-4f42` inspected Antigravity and Grok files read-only. The Antigravity token file `~/.gemini/antigravity-cli/antigravity-oauth-token` holds access and refresh fields and an access expiry about one hour out. Its usage cache `~/.local/state/omarchy/agents/usage/agy.json` had a blank auth status, which proves nothing. Main's `~/.grok/auth.json` holds several issuer entries; basement has no default `auth.json`. `agy --help` shows `login` and `usage` but no status command. `grok whoami` reports account status, but its output needs sanitizing and its side effects are unverified.

Two facts constrain the design:

- A CLI status reports local credential state. It does not prove the provider still accepts the session.
- An expired access token with a refresh token present does not mean sign-in is required.

Agent Quota is not a safe source. `agent_quota/quota_picker/refresh.py` runs `omarchy-agent-usage-update --force --limits-only`, which writes state and may run collectors.

## Rules every probe follows

1. **Read-only.** No probe refreshes a token, starts a login, writes a file, or runs a command whose side effects are unverified. `grok whoami` and Agent Quota stay out until proven side-effect free.
2. **No secrets or PII.** Adapters parse credential files in memory and return only booleans, an expiry timestamp, and a state. They never return token values, account emails, user IDs, issuer URLs that embed tenants, or raw command output. A unit test feeds fixtures holding marker secrets and fails if any marker reaches the result, the JSON output or a log.
3. **Existing SSH masters only.** Remote hosts are probed only when `offload_guard.master_error` reports a live master, using `BatchMode=yes` and a short `ConnectTimeout`, as `offload_probe.probe_host` does. A missing master gives the host the state `unreachable`. The probe never opens a new connection, prompts, or SSHes back to the dispatching machine.
4. **Non-prompting keyring.** The Antigravity adapter reads the keyring only when it is already unlocked and the read cannot prompt. Otherwise it falls back to the token file.
5. **Explicit unknowns.** Missing evidence yields `unknown` or `unavailable`, never `sign_in_required`.

## Provider states and evidence

Each cell of the matrix carries one state and a short evidence label, such as `codex login status` or `token file`.

| State | Meaning |
| --- | --- |
| `ok` | Credentials present; access unexpired, or a refresh token present with a known session expiry beyond 7 days. |
| `refreshable` | Access expired, refresh token present, no known session expiry. Not a sign-in failure. |
| `expiring` | Known session expiry within 7 days. |
| `sign_in_required` | Credentials absent, or the CLI or provider confirms rejection. |
| `unknown` | Evidence unreadable, ambiguous, locked keyring, or a network error. |
| `unavailable` | The CLI is not installed on that host. |
| `unreachable` | No live SSH master for the host. |

The adapters:

- **Codex.** Run `codex login status` with a timeout and map its exit status and fixed phrases to `ok` or `sign_in_required`. Discard the rest of its output.
- **Claude.** Run the Claude CLI's auth status command used in the audit with a timeout. Map its fields to a state and discard the rest. Confirm during implementation that it neither refreshes nor writes.
- **Antigravity.** Read keyring service `gemini`, username `antigravity`, under rule 4; else read the token file. Accept `token.access_token`, `token.refresh_token` and `token.expiry`, or the same keys at top level. Report presence and expiry only.
- **Grok.** Honor `GROK_HOME` and the selected account. Parse `auth.json` for the selected issuer's entry and read its key presence, `refresh_token` presence and `expires_at`. With several issuers and no selection, report `unknown`.

## Module boundaries and responsibilities

The work adds one package, `plugin/scripts/agent_ops/auth_status/`, and one CLI hook.

| Module | Owns | Does not own |
| --- | --- | --- |
| `auth_status/model.py` | State enum, `ProviderAuth` result type, the state rules above, and the 7-day threshold. | I/O. |
| `auth_status/adapters.py` | One pure function per provider that maps parsed file or CLI evidence to `ProviderAuth`. | Running commands or SSH. |
| `auth_status/probe.py` | The self-contained probe that runs on a host, reads files, runs the two CLI status commands, and prints one sanitized JSON object of plain fields. It reuses the existing `offload_probe` remote-probe format: a `python3 -c` body sent as the SSH remote command that prints one flat JSON object on stdout, which the caller reads with `jsontypes.loads_object` and validates field by field, as `probe_host` does. | Hosts, warnings. |
| `auth_status/matrix.py` | Host fan-out through `offload_guard` and the existing runner, timeouts, and the `unreachable` state. | Provider parsing. |
| `auth_status/warn.py` | Daily check, deduplication and repeat state. | Probing. |
| `cli.py` | Registers `agent-ops auth status [--json] [--host NAME]`. | Logic. |

Dependencies point one way: `cli` → `matrix` and `warn` → `probe` and `adapters` → `model`. `probe.py` imports only the standard library so it can run remotely.

## Daily warning

A user timer, `agent-ops-auth-check.timer` with its service, runs `agent-ops auth status --warn` once a day on the dispatching machine. It warns when a cell is `sign_in_required`, or `expiring` within 7 days. It repeats the warning once a day until the cell clears, and sends a cleared notice once. A small state file under the existing agent-ops state directory, keyed by host and provider, holds the last state and the date of the last warning. It holds no credential data. `unknown`, `unreachable` and `unavailable` appear in a separate daily summary line and never raise a sign-in warning. Warnings go through `notify.py`; this plan does not add a new channel.

## Verification

- Adapter tests cover each state for each provider, using fixture files and recorded CLI output, including expired access with refresh, absent files, malformed JSON, several Grok issuers, and top-level versus nested Antigravity keys.
- The secret-marker test from rule 2 runs over every adapter, the JSON output and the warning text.
- A read-only test runs `probe.py` against a fixture home under a read-only bind or permission set and asserts no file changed, using recorded modification times.
- Matrix tests stub `offload_guard.master_error` to prove that a missing master yields `unreachable` without a connection attempt.
- Warning tests use a fixed clock for the threshold edge, deduplication, daily repeat and the cleared notice.
- Before enabling the timer, a manual run on main, basement, legion and asus is compared with the audit briefs. Basement Antigravity remains `unknown` until a non-prompting source is confirmed.
- Run `wait-for-cpu` if installed, then `just ci`.

## Sprawl scope

The package is new production code under `plugin/**/*.py`, so the growth gate applies. Register `auth_status` and its edges to `cli`, `offload_guard`, `notify` and the existing runner under the applicable Sprawl rules. If those edges need accepted exceptions, file a decision brief for the lead before implementation rather than raising `max_accepted`. Keep each module within the file complexity limit.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 1 | 0 | One `auth_status` package. |
| New external services or daemons | 0 | 0 | 0 | One systemd timer runs the existing CLI. |
| New protocols or wire formats | 0 | 0 | 0 | The probe reuses the existing `offload_probe` format: one flat JSON object on stdout over an existing SSH master, read with `jsontypes.loads_object`. `--json` prints the same parsed objects. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Adapters are plain functions. |
| New lines, estimated | 1,200 | 1,100 | 0 | About 80 model, 200 adapters, 150 probe, 120 matrix, 120 warn, 30 CLI hook, 20 timer and service units, and 400 tests. |

## Library search

Not needed: no existing library reports sign-in state across the Codex, Claude, Antigravity and Grok CLIs, so each adapter only parses that CLI's own status output or credential file with the standard library. Checked on main on 2026-12-18: the repo's `pyproject.toml` has no runtime dependencies, and the Python `keyring` package is not installed. `probe.py` must import only the standard library to run remotely, which rules out `keyring` there; the Antigravity keyring read uses the system `secret-tool` (`/usr/bin/secret-tool` on main) under rule 4. SSH reuse comes from the existing `offload_guard` and `offload_probe`, and warnings from `notify.py`.

## Out of scope

Refreshing tokens or signing in, proving provider acceptance, `grok whoami`, Agent Quota integration, and verifying basement Antigravity sign-in.
