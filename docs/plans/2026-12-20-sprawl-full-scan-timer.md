---
kind: plan
status: built
created: 2026-12-20
last_verified: 2026-12-21
---

# Give the weekly full Sprawl scan its own copied systemd timer

The daily garden pass cannot run a full Data Engine Sprawl scan. This plan adds a
dedicated weekly user timer that waits for a CPU slot, then caps only the scan at 240
seconds. The installer copies the unit files. A later build dispatch implements the
units, installer flag, and tests. This document changes no live install.

## Agent Index

- **Kind:** plan
- **Status:** built
- **Read when:** adding the weekly full Sprawl scan timer, changing its unit timeout, or
  copying those units through `scripts/install.bash`.
- **Search terms:** weekly full Sprawl scan, agent-sprawl-full-scan, wait-for-cpu,
  TimeoutStartSec, data-engine, copy-not-symlink, weekly scan, portfolio filing.

## Goal

Give Data Engine a weekly `agent-practice-sprawl check --full` that finishes with every
source available. Brief `b-20261220-1705-a79d` measured the current daily path: garden
runs `check --no-update` with a 45 second subprocess cap and a default 20 second budget.
That run left 18 sources unavailable. The same brief measured
`check --full --no-update --budget-seconds 180` at 92.995 seconds with 0 unavailable
sources.

Brief `b-20261220-1718-6203` then ran the full scan behind `wait-for-cpu`. The scan still
matched that earlier result: exit 0, 2999 findings, 573 fail, 93 seconds, 0 unavailable.
`wait-for-cpu` queued 4 minutes 11 seconds first, because all 3 build slots were held. A
single `TimeoutStartSec=240` around the wrapper would have killed the job during the
queue wait. The unit timeout must cover queue wait and scan as separate budgets.

Keep `agent-garden.timer`, `garden_repos.check_sprawl`, and the Data Engine justfile
per-commit gate unchanged. Garden cannot host the full scan: `check_sprawl` caps each
repo at 45 seconds, and every repo shares the 180 second `REPO_SCAN_SECONDS` pass.

## Architecture

Add two user units under `plugin/systemd/`: `agent-sprawl-full-scan.service` and
`agent-sprawl-full-scan.timer`. The service is a oneshot. It waits up to 300 seconds for
a CPU slot, then runs the full scan under `timeout --kill-after=10 240`. Standard output
goes to the state file `data-engine.json`. A later portfolio-filing step, after the
Sprawl scorecard work lands, can replace `ExecStart` with a script that reads that
JSON, runs `portfolio --format json`, and files an info brief. The weekly scan unit
needs no portfolio dependency.

Install those units by copy, using the same `copy_unit_file` helper as the dashboard
service and `agent-garden.service`. Do not add a `link_timer_units` path for this timer.
A copied unit stays a regular file in the user systemd directory, so a later snapshot
edit cannot change the installed bytes until the installer copies again.

Leave live enablement to a separate install step after the build lands. The build
dispatch proves the units and installer in `tests/install-smoke.bash` and a pytest twin
of `test_repo_scan_budget_fits_unit_timeout`.

## Tech Stack

systemd user units, `scripts/install.bash`, `tests/install-smoke.bash`, pytest, the
installed `wait-for-cpu` and `agent-practice-sprawl` commands, and `timeout` from
coreutils.

## Global Constraints

- This plan dispatch is docs-only. It adds the plan file and no unit, installer, or test
  change.
- The later build dispatch does not install or enable the timer on the live host.
- Garden's 05:15 scan, `garden_repos.py`, and the Data Engine justfile stay as they
  are.
- Queue wait stays outside the 240 second scan cap.
- `TimeoutStartSec` is 600, which is at least `--max-wait` 300 plus scan cap 240 plus 60.
- The installer copies unit files. It does not symlink this service or timer.
- Enabling the timer stays a separate operator step, matching the maintenance timer.
- The weekly scan writes JSON only. Portfolio filing waits for the later filing step.

## Current daily scan cannot host a full check

No Sprawl or portfolio timer exists today. The only scheduled Sprawl scan is
`agent-garden.timer` at 05:15, which starts `agent-garden.service`. The garden service sets
`TimeoutStartSec=300` and `MemoryMax=32G`. Garden then calls
`garden_repos.check_sprawl`, which runs
`check --no-update --format json`. The default budget is 20 seconds. The subprocess cap
is `sprawl_seconds()`, 45 seconds when the repo sets no stage timeout. All repos share
`REPO_SCAN_SECONDS=180`. `test_repo_scan_budget_fits_unit_timeout` pins the garden unit
at or above 180 plus 60.

Maintenance runs at 06:15. The weekly scan uses Sunday 03:30 so it stays clear of both
jobs. Brief `b-20261220-1718-6203` checked that calendar. The next fire after that brief
is 2026-12-27 03:30 EST.

## Service unit keeps queue wait outside the scan cap

Create `plugin/systemd/agent-sprawl-full-scan.service` with this content. The repository
comes from `SPRAWL_SCAN_ROOT` in `~/.config/agent-ops/sprawl-full-scan.env`, and the result
file takes the repository's directory name:

```ini
[Unit]
Description=Weekly full Agent Practice Sprawl scan of one repository

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
MemoryMax=16G
TimeoutStartSec=600
StateDirectory=agent-ops/sprawl-full
# SPRAWL_SCAN_ROOT is the repository to scan.
EnvironmentFile=-%E/agent-ops/sprawl-full-scan.env
ExecStart=/bin/sh -c 'd=%S/agent-ops/sprawl-full; [ -d "$SPRAWL_SCAN_ROOT" ] || { echo "Set SPRAWL_SCAN_ROOT in sprawl-full-scan.env" >&2; exit 2; }; n=$(basename "$SPRAWL_SCAN_ROOT"); %h/.local/bin/wait-for-cpu --max-wait 300 --fail-on-timeout || exit $?; timeout --kill-after=10 240 %h/.local/bin/agent-practice-sprawl check --full --no-update --budget-seconds 180 --format json --root "$SPRAWL_SCAN_ROOT" >"$d/$n.json.tmp"; rc=$?; if [ "$rc" -eq 0 ] || [ "$rc" -eq 1 ]; then mv -f "$d/$n.json.tmp" "$d/$n.json" || exit 2; fi; exit "$rc"'
SuccessExitStatus=1
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin:%h/.local/share/mise/shims
```

`SuccessExitStatus=1` treats a Sprawl findings exit as a completed scan. The JSON file
still records the findings. The start command runs `wait-for-cpu` with no command, so
the slot stays held until the shell exits. If the slot never arrives, the shell exits
with the wait status and never opens the tmp file. `--fail-on-timeout` uses exit 124.
Only after a slot does the shell write `data-engine.json.tmp` and replace
`data-engine.json` when the scan exits 0 or 1. A wait or timeout failure leaves the
last complete JSON in place.
Do not pair `StandardOutput=truncate:` with a later `mv`: truncate runs again for later
service commands and can replace the published file with an empty one.
`StateDirectory=agent-ops/sprawl-full` creates the directory that `%S` names. Use the
same `PATH` as `agent-garden.service`.

`wait-for-cpu --max-wait 300 --fail-on-timeout` owns the queue wait. `timeout
--kill-after=10 240` owns the scan. systemd's 600 second start timeout covers both, plus
60 seconds of slack. The investigation run queued 251 seconds, so 300 seconds of wait
budget is the measured floor plus margin.

## Timer unit runs Sunday morning before garden

Create `plugin/systemd/agent-sprawl-full-scan.timer`:

```ini
[Unit]
Description=Run the weekly full Sprawl scan on Sunday at 03:30

[Timer]
OnCalendar=Sun *-*-* 03:30:00
RandomizedDelaySec=10min
Persistent=true

[Install]
WantedBy=timers.target
```

`Persistent=true` runs a missed Sunday scan after boot. That catch-up can overlap the
05:15 garden pass or cleanup. `RandomizedDelaySec=10min` matches the maintenance timer.

## Installer copies the units and leaves the timer disabled

Add a `sprawl_full_timer` flag, `--sprawl-full-scan-timer`, at the same parse, dry-run,
refresh-only, systemctl, and apply sites as `maintenance_timer`. Those sites currently
sit near lines 347, 380, 400, 424-428, 447-451, 617-621, 777-779, 788, and 800-802 of
`scripts/install.bash`. Line 788 is the apply guard: without `sprawl_full_timer` there,
`--host auto --sprawl-full-scan-timer` can skip the copy. Update the usage line too.

On apply, copy both unit files with `copy_unit_file` from the installed snapshot, the
same helper `copy_dashboard_service` uses. Print that the units were copied and that the
timer stays disabled. Dry-run prints the matching preview and writes nothing. Run
`systemctl --user daemon-reload` after a copy or remove.

`--systemd` refresh recopies both installed copies when the snapshot bytes differ,
following the regular-file `agent-garden.service` branch in `refresh_systemd`. Fail if
either snapshot unit is missing. Current refresh recopies only `agent-garden.service`,
so the scan units need that same regular-file branch.

Uninstall removes a managed copy and a managed `timers.target.wants` link. Enable points
the wants link at the local copied timer, not at a snapshot path. Current
`unlink_timer_units` drops a wants link for a copied timer only when the wants target is
a snapshot path, and it skips a unit path that is not a symlink. Remove a wants link
that resolves to the managed copied timer, then remove each regular-file unit only when
its bytes match a managed snapshot unit of the same name.

Do not enable the timer in the installer. Do not run the live install in the build
dispatch.

## Smoke and pytest pin the timeout split

Extend `tests/install-smoke.bash` beside the maintenance-timer checks:

- Dry-run names the copy and writes no unit file.
- After `--sprawl-full-scan-timer`, both destinations are regular files, not symlinks,
  and `cmp` matches the snapshot. That flag alone takes the refresh-only path.
- Also install with `--host none --sprawl-full-scan-timer` so the line 788 apply guard
  copies both units.
- `grep -Fxq` finds the `ExecStart` line, `OnCalendar=Sun *-*-* 03:30:00`, and
  `TimeoutStartSec=600`.
- The timer has no `timers.target.wants` link.
- `--systemd` recopies both units after the snapshot bytes change.
- A planted wants link is present before uninstall.
- Uninstall leaves an unmatched regular file in place.
- `--uninstall --sprawl-full-scan-timer` removes the copied units and a managed wants
  link.
- `just test-install` covers these smoke cases.

Add `plugin/tests/test_sprawl_full_scan_timer.py` as the pytest twin of
`test_repo_scan_budget_fits_unit_timeout`. Read `TimeoutStartSec` from the service file.
Parse `--max-wait 300` and `timeout --kill-after=10 240` from `ExecStart`. Assert
`TimeoutStartSec >= 300 + 240 + 60`. Also assert the scan cap is the `timeout`
argument. Assert that the start command runs `wait-for-cpu` before the scan
redirect. Assert that it publishes JSON only when the scan exits 0 or 1, and that
it leaves `data-engine.json` unchanged on wait or timeout failure. A later edit
cannot fold queue wait back into a 240 second unit timeout. Add
`test_installer_copies_full_scan_units`, which fails
unless `scripts/install.bash` copies both unit names with `copy_unit_file` and
`tests/install-smoke.bash` asserts both destinations are copies and not symlinks,
covers the `--host none --sprawl-full-scan-timer` apply path, and uninstalls those
copies.

`tests.garden` already measures 1,617 nonblank lines against `budget_lines` 1,394.
`agent_ops.garden` measures 2,423 against 1,851. `agent_ops.garden_sprawl` measures 500
against 458. Claim the new test file only after a fresh measure. Add its path to an
existing module `tests` list. Request a lead grant if that module would exceed its cap.
Do not open a new `tests.*` module in this unit.

On this worktree, `plugin/tests/test_garden_repos_budget.py` is currently unclaimed and
falls through to the `tests` catch-all. Leave that file unchanged.

## Later portfolio filing reads the JSON after the scorecard lands

The later portfolio-filing step waits for the Sprawl scorecard work. It can switch
`ExecStart` to a script that reads `data-engine.json`, runs `portfolio --format json`,
and files an info brief. That script is out of scope for the weekly scan build. The
weekly scan stores the full-scan JSON and stops.

## Units

The unit files and installer sit outside the Python charters. The modules cell stays
empty. The pytest file is claimed during the build, after measure.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| a1 | Copy the weekly full-scan timer | | | yes | `just test plugin/tests/test_sprawl_full_scan_timer.py` and `just test-install` |

## Acceptance contract

```toml
[[unit]]
id = "a1"
title = "Copy the weekly full-scan timer"

[[unit.check]]
kind = "path"
path = "plugin/systemd/agent-sprawl-full-scan.service"

[[unit.check]]
kind = "path"
path = "plugin/systemd/agent-sprawl-full-scan.timer"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_sprawl_full_scan_timer.py::test_full_scan_timeout_covers_queue_and_scan"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_sprawl_full_scan_timer.py::test_installer_copies_full_scan_units"
```

The named test is an implementation deliverable. The contract follows the
[plan verification format](2026-12-20-plan-verification.md#every-unit-carries-an-acceptance-contract).

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | This docs change adds no module. The later build adds unit files, installer copy, and one pytest file. |
| New external services or daemons | 0 | 0 | 0 | This docs dispatch adds no timer. The later build adds one user timer of the same class as maintenance. |
| New protocols or wire formats | 0 | 0 | 0 | The scan writes existing Sprawl JSON to a state file. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | The unit calls wait-for-cpu, timeout, and agent-practice-sprawl directly. |
| New lines, estimated | 0 | 0 | 0 | Docs-only dispatch. |

## Library search

not needed: systemd user timers, wait-for-cpu, coreutils timeout, and the existing
installer copy helper already cover the weekly scan job.

## Out of scope

This plan does not change garden, Data Engine's justfile, Sprawl itself, or the live
systemd user session. It does not enable the timer. Portfolio scorecard work stays in
the later Sprawl scorecard and filing units.
