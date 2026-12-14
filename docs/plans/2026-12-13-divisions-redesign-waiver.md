---
kind: plan
status: active
date: 2026-12-13
last_verified: 2026-12-13
---
# Redesign waiver for agent_ops.divisions

The Agent Practice lead granted the Sprawl redesign waiver for `agent_ops.divisions` and set January 13, 2027 as the redesign target. Lead decision `b-20261214-0317-b9b1` cites expert verification `b-20261214-0317-6cdf` for request `b-20261214-0313-551e`.

## Why Sprawl asks for a redesign

Sprawl requires redesign approval after two budget increases within 30 days. Divisions rose from 1,200 to 1,210 lines on December 10, 2026. Divisions rose to 1,416 lines on December 13 to support lead-to-worker messaging and test the real ownership check. Grant `b-20261214-0306-f48f` covers bug `b-20261214-0211-be8a`.

## Redesign target

By January 13, share the Herdr fakes across the two ownership tests and bring divisions to 1,400 nonblank lines or fewer. Keep all eight ownership cases and the test that checks for a refusal, a retry with `--outside`, and a delivered receipt. Only measured lead grants apply until then. Keep the divisions cap at 1,416 and defer any further increase until the redesign lands. Route any new module to the owner. [Full redesign conditions](2026-12-13-dispatch-message-cli-redesign-grants.md#overseer-approvals)

Overseer approved redesign of agent_ops.divisions: agent-practice: 2026-12-13: "Only measured lead grants until the 2027-01-13 redesign."

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
|---|---|---|---|---|
| New modules or packages | 0 | 0 | 0 | |
| New external services or daemons | 0 | 0 | 0 | |
| New protocols or wire formats | 0 | 0 | 0 | |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines, estimated | 0 | 0 | 0 | |

## Library search

not needed: this plan records an approval and changes no code
