---
kind: plan
status: active
date: 2026-12-13
last_verified: 2026-12-13
---
# Redesign waiver for agent_ops.cli

The owner waived the Sprawl redesign check for `agent_ops.cli` on 2026-12-13, when they granted its budget raise from 1570 to 1573 lines. The cli budget stays at 1573 until the redesign below lands.

## Why Sprawl asks for a redesign

Sprawl reports `redesign-due` when a module's `budget_lines` is raised twice within 30 days. `agent_ops.cli` was raised on 2026-12-09, from 1560 to 1570, for `start --handoff` (h-20261209-2205-fc67). It was raised again on 2026-12-13, from 1570 to 1573, for the `agent-ops hold` command from 96186e5 (h-20261213-2210-732c). The second raise adds one import, one register call and one handler row.

## Owner approval

The owner answered decision brief b-20261213-2235-09d2 at about 17:38 EST on 2026-12-13. The approval is by the owner, in class `sprawl-beyond-remit`. practice:ovr read it from the `agent-ops decisions` record. The quote below is that recorded answer text, not a quote typed in chat.

Owner approved redesign of agent_ops.cli: 2026-12-13: "Approved: new module agent_ops.merge_holds (budget 530 lines), agent_ops.cli budget 1570->1573 with redesign-due waiver, and the 7 module edges in b-20261213-2235-09d2 (digest 24045e8c031a)."

## Redesign target

The target date for the cli redesign is 2027-01-13. This date comes from practice:ovr's plan, not from the owner. Until then, each further cli raise needs a measured practice:ovr lead decision under delegation b-20261213-2136-2d1b, in merge order: chat to 1576 (b-20261213-2323-00d1), desks to 1579 (b-20261213-2349 lead decision on b-20261213-2348-93e0), then division pause re-measured. The 1573 cap was plan-author text, not part of the owner answer.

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
