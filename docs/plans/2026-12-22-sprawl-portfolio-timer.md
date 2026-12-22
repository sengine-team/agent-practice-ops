---
kind: plan
status: built
created: 2026-12-22
last_verified: 2026-12-22
---

# Run the Sprawl portfolio scorecard after the weekly full scan

`agent-sprawl-full-scan.service` runs `agent-practice-sprawl portfolio` as its last step. No service or timer is
added. [Weekly portfolio scorecard](../../plugin/README.md#weekly-portfolio-scorecard) holds the operator facts.

## Agent Index

- **Kind:** plan
- **Status:** built
- **Read when:** changing the full-scan service, its time limit or its network settings.
- **Search terms:** portfolio scorecard, agent-sprawl-full-scan, unshare, TimeoutStartSec, portfolio.toml.

## Decisions

- Each step runs in its own subshell. `wait-for-cpu` anchors a slot to that shell, so each step waits for and frees
  its own slot.
- The service fails if either step failed, and the journal names each failed step. A full scan exit of 1 still means
  findings and stays a success.
- Without `portfolio.toml` the second step prints one line and the service keeps the scan's exit status.
- Only the scorecard step is offline. A full scan of Series Engine with `RestrictAddressFamilies=AF_UNIX` still exited
  0 but reported `dead-code` and `jscpd` unavailable, so the unit does not set it.
- `TimeoutStartSec` is 1380: two 300 second slot waits, a 240 second scan cap, a 480 second scorecard cap and 60
  seconds of slack. Measured scorecard runs took 188 to 397 seconds.
- A run that starts at 03:40 and uses the whole limit ends at 04:03, before cleanup at 04:40.

## Checks

`plugin/tests/test_sprawl_full_scan_timer.py` covers both steps' exit statuses, the offline settings and the time
limit. `tests/install-smoke.bash` covers the refresh of copied units. Live installation is a separate step.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | The change edits existing files and adds this plan. |
| New external services or daemons | 0 | 0 | 0 | The existing full-scan service gains a second step. |
| New protocols or wire formats | 0 | 0 | 0 | `portfolio` writes its existing snapshot and report. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | The unit calls the existing commands directly. |
| New lines, estimated | 123 | 123 | 0 | Added lines in the diff, this plan included. |

## Library search

not needed: the existing service, wait-for-cpu, coreutils timeout, unshare and the `portfolio` command cover the job.
