---
kind: feature
status: active
date: 2026-12-13
last_verified: 2026-12-22
actors: [human, llm]
surfaces: [cli]
---

# Pause a division so the tick leaves its work alone

`agent-ops divisions pause NAME...` stops the tick timer from touching a division's work. The tick leaves a paused division's runs, handoffs, standing-order reminders, queued dispatches and finished dispatches where they are. `agent-ops divisions resume NAME...` lets the next tick pick them up again. Active divisions and General Staff (`oversee`) run as before.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-22
- **Read when:** the owner wants only some divisions on, or a paused division may explain why a handoff or run was skipped.
- **Search terms:** pause division, resume division, paused divisions, divisions pause, divisions resume, divisions paused, active divisions, tick timer, paused-divisions.json.
- **Relates to:** [Standing handoffs](standing-handoffs.md), [dispatch admission queue](dispatch-admission-queue.md), [offload dispatch](offload-dispatch.md) and [merge holds](merge-holds.md).

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.division-pause-cli` | Pause, resume or list divisions. | human, llm | cli |
| `feat.division-pause-tick` | The tick and its timer jobs skip every paused division. | llm | cli |

## How to get to it

- `agent-ops divisions pause NAME...` pauses each named division. A name can be a division's configured name or its short label, which resolves to the configured name.
- `agent-ops divisions resume NAME...` resumes each named division.
- `agent-ops divisions paused` lists paused divisions and when each was paused. With `--json` it returns the names only, as `{"paused": [...]}`.

The store is `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/paused-divisions.json`.

## Driving it

1. Pause the divisions the owner wants off in one command, for example `agent-ops divisions pause books media homelab`. Each name prints `NAME: paused.` or `NAME: already paused.`, plus a warning when it is not a configured division. An unknown name is still stored, so check the warning for typos.
2. `oversee` cannot be paused. Pausing it prints `oversee: never paused; General Staff always runs.` and changes nothing.
3. The tick and the separate commands the tick timer runs each skip a paused division:
   - `agent-ops tick` and `agent-ops tick-schedule` skip runs whose repository resolves to a paused division. `tick-schedule` starts no `agent-ops-tick-run@` service for them. A targeted `agent-ops tick RUN` prints `Run RUN skipped because division NAME is paused.`
   - `agent-ops handoff deliver` neither delivers the division's queued handoffs nor sends standing-order reminders for them.
   - `agent-ops dispatch-queue drain` neither launches the division's queued dispatches nor files their long-wait briefs.
   - `agent-ops tick-dispatches` neither merges the division's finished build dispatches nor collects its offload dispatches, which also means no brief relay and no expiry.
   - Every timer and automatic pointer pass types into a paused division's desk only what [Pointer flushes](#pointer-flushes) allows.
4. `agent-ops divisions resume NAME` returns the division to normal and prints `NAME: resumed.`, or `NAME: was not paused.`. The next tick delivers, launches, merges and collects everything it held, in the usual order. Resume also closes the open pause notices, releases lead holds whose only reason was the pause, and queues one notice that the division is active. An owner hold stays open and is reported. If the hold store or a notice cannot be read, resume prints the failure and still wakes the desk.

## Pointer flushes

A paused division's desk gets three things from a timer or automatic pass: a pause or resume notice, the sleep request of an idle desk, and a message a session sent with `agent-ops message --kind wake`. The sleep request is allowed by its notice ID, and a sent message is recognised by its stored message receipt. Everything else, such as handoffs, merge outcomes and alerts, stays owed until `resume`, and held work raises no stale pointer finding. Workers of a paused division are not held. A wake message sent by a session to a paused desk that is awake types at once and delivers its held work with it.

A test fails when a `flush_pointers` call does not pass `hold_paused`.

| Caller | Started by | Paused work |
|---|---|---|
| `desks sleep` pass, `garden --notify`, `decisions tick`, `oversee --rotate` | timer, or a session running the same command | held |
| Sleep request of an idle desk | `desks sleep` | held, except the request |
| `handoff deliver --timed`, dispatch outcomes, lead wake from a tick | timer | held |
| Brief notice, `start --spawn-route` | side effect of a session or timer command | held |
| `garden --escalate` | timer | skips a paused division, and holds |
| Retry of a failed message receipt | timer (`clean`, `garden`, `tick`) or `message check-stale` | held, except sent messages |
| `handoff deliver`, `handoff add`, `message --kind wake` | person or session | typed: an explicit request |
| Oversee pointer (`flush_oversee`) | any | not applicable: General Staff is never paused |
| Idle or forced prompt of a message, including its retry | session, or timer retry | typed: only that message's own text |
| Executor recovery `continue` | timer | typed: resumes an interrupted turn, adds no work |
| First prompt of a new session (dispatch, route, leader start) | person, session or timer | typed: the new session's brief; queue drain skips paused divisions |

## Gotchas

- A run's division comes from its units repo, or its first repo, matched against the configured divisions. A run in a repo no division claims is never paused.
- A pause does not stop a direct `agent-ops dispatch`, and it does not stop `clean`, `layout`, `oversee --rotate` or `decisions tick`.
- An unreadable or corrupt store pauses nothing, and the next `pause` or `resume` replaces it without warning, so earlier pauses are lost. Writes are atomic and locked, so this needs outside damage. After editing the file by hand, run `divisions paused` and pause again whatever is missing.
- An all-runs `agent-ops tick` and `tick-schedule` still escalate stale message receipts for every division, paused or not.

## Verification

- `plugin/tests/test_division_pause.py` covers the CLI, including the full seed of five configured active divisions plus `oversee`, and twelve paused divisions, the `oversee` refusal, unknown-name warnings and a corrupt store. It also covers run-to-division resolution and one skip test each for handoff delivery, standing-order reminders, queue drain, dispatch merge, offload collection and `tick-schedule`. An isolated tick test runs `agent-ops tick` against a temporary state dir with the per-run tick and the dispatch step stubbed. It checks that the paused run is skipped, then resumes the division and checks that both runs tick.
- A live tick through the systemd timer is Unrun: this change installs and starts no timer.
