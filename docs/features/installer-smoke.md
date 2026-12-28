---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-22
actors: [human, llm]
surfaces: [cli]
---

# Check the installer in a disposable environment

Run the installer against temporary host configurations to check installation, repeat installation and failure handling.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-22
- **Search terms:** just smoke, host installation, command conflict, snapshot.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.replay-installer` | Exercise unified `./install.sh` host selection, repeat installation, `--dry-run`, and `--uninstall` across supported hosts. | human, llm | cli |
| `feat.check-install-refusal` | Check that command conflicts and a changed snapshot stop installation. | human, llm | cli |

## How to get to it

Run `TMPDIR=/var/tmp just smoke` from the repository root. The fixture provides Claude, Codex, Grok, and Antigravity
(`agy`) host commands and drives `./install.sh` (dispatched to `scripts/install.bash`).

## Driving it

1. Use `./install.sh` (or `just install`) to install the CLI and register every available host, or select hosts
   explicitly with `--host auto|all|claude|codex|grok|agy|none|CSV`. Add `--revision REV` for an earlier commit,
   `--dry-run` to preview, `--systemd` to refresh managed user units, `--uninstall` to remove registrations, or
   `--skip-cli` / `--cli-only` to split launcher and host work. On revisions before the workshop cleanup migration,
   `--cleanup-timer` links the daily units and leaves enablement to the operator. On revisions with the migration,
   it refreshes user units from the installed snapshot and applies the cleanup migration.
2. Check the smoke suite's final exit status. Zero means all installation, idempotency, uninstall, and refusal
   assertions passed.
3. The replay checks the installed `agent-ops` command link and exercises it. Reinstalling Codex preserves its
   trusted hook file.
4. The replay places an existing command at the destination and later changes a snapshot. It checks that the
   installer refuses both cases.
5. On a revision with the cleanup migration, the replay checks that the installer refuses to proceed while the daily
   cleanup service is running. With the service idle, it checks that the installer stops and masks the daily
   timer before it starts the light and deep timers, carries forward the daily timer's enablement, and preserves the
   daily service drop-in. It also checks that `--uninstall --cleanup-timer` removes the two tiers, restores the saved
   daily timer and retains its enablement link. See the [install instructions](../../README.md#install-for-one-host)
   for the revision rollback command.

## Gotchas

- `./install.sh --sprawl-full-scan-timer` copies the weekly full-scan service and timer. Enabling the timer is a
  separate action. If the service cannot rename its result into place, it reports failure and preserves the previous
  JSON file. An install also refreshes copied full-scan units without enabling or disabling the timer. The same service
  then runs the [weekly portfolio scorecard](../../plugin/README.md#weekly-portfolio-scorecard).
- A CLI install that excludes Claude leaves its host registration alone. When `claude` and `jq` are available, a
  different Claude marketplace path can trigger an advisory warning. The warning alone does not fail the install.

Expected refusal messages appear during a passing run. The installer reads the committed revision. Commit installer
changes before testing them through the snapshot.

For the daily repository maintenance checks, `--maintenance-timer` links the service and timer from the installed
snapshot. The smoke test checks that the installer leaves the timer disabled and that `--maintenance-timer
--uninstall` removes its managed links. [Repository maintenance](repository-maintenance.md) covers the check itself.

## Verification

The smoke test does not record the full verification of a commit. Use `agent-ops verify --full [--repo PATH]` for that,
as described in the [README install section](../../README.md#install-for-one-host).

- Commit `dea64bf` unified host selection and registration behind `./install.sh` and `scripts/install.bash`.
- `TMPDIR=/var/tmp just smoke` passed against the committed checkout with disposable Claude, Codex, Grok, and
  Antigravity host commands. Real host registration is Unrun (external side-effect).
