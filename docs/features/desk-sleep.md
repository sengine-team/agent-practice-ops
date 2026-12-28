---
kind: feature
status: draft
date: 2026-12-13
last_verified: 2026-12-27
---

# Desk sleep and wake

An idle division desk (`<short>:ovr`) can end its agent process to free RAM and
start again when work arrives for it. Its workspace stays open with a
`<short>:ovr-sleeping` tab, so the Herdr layout does not move. The general
`oversee` desk never sleeps.

## Agent Index

- **Kind:** feature
- **Status:** draft
- **Last verified:** 2026-12-27
- **Read when:** checking which desks are asleep, sleeping an idle desk, or finding
  out why a desk stayed awake or started again.
- **Search terms:** desk sleep, desk wake, idle desk, free RAM, sleeping tab,
  agent-ops desks, desk-sleep event, desk-wake event.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.desk-status` | See which division desks are awake, sleeping or stopped. | human, llm | cli |
| `feat.desk-sleep` | Sleep idle division desks after they write a handoff note. | human, llm | cli, systemd |
| `feat.desk-wake` | Start a sleeping desk when a handoff, message or brief arrives for it. | llm | cli |

## How to get to it

Run `agent-ops desks`. It prints one line per division desk, then a count:

```text
ap:ovr   awake (idle, claude)
sys:ovr  sleeping since 16:20, 812 MiB freed
desks: 1 awake, 1 sleeping, 0 stopped; oversee never sleeps
```

A desk is sleeping when its workspace is open and its agent has ended. It is
stopped when it has no workspace, and nothing starts it then.

## Driving it

1. Preview with `agent-ops desks sleep --dry-run`. Each desk reports
   `would sleep`, or `kept ... awake` with every reason.
2. Run `agent-ops desks sleep`, or name divisions: `agent-ops desks sleep sys books`.
   Only an orchestrator session may run it.
3. A desk sleeps only when every check below passes:
   - Herdr reports it `idle` or `done`, unchanged for the configured minutes.
   - It is not asking the owner a question: no active decision record for its
     division, no decision record on its pane, and no question dialog on its screen.
   - Its composer holds no typed, unsent input.
   - It has no active worker in its `<short>:ao` workspace. A paused division
     still waits for its workers to checkpoint.
   - If the division is unpaused, it has no active run.
   - If the division is unpaused, it has no undelivered handoff and no unread
     inbox message. A paused desk sleeps past queued work, and
     `agent-ops divisions resume` wakes it.
   - The idle minutes count from the last change Herdr reported. Each
     `agent-ops handoff deliver` pass, which the tick runs every minute,
     records every desk's state so the count does not restart at the next look.
4. The desk also needs a handoff note written during its current session at
   `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/prompts/handoff-<agent>.md`,
   where `<agent>` is the desk's agent name, such as `ovr-ap`. Without one, the
   command queues a request in the desk's inbox, types the inbox pointer when the
   desk is idle, and waits up to `--wait` seconds (default 300). The desk stays
   awake if Agent Ops cannot send the pointer or the note never arrives. The
   command prints each line as it happens, and a `waiting up to ...` line
   before the wait, so a long wait is never silent.
5. To sleep the desk, Agent Ops opens the sleeping tab and closes only the
   desk's own pane. Other tabs in the workspace, plain shell tabs included, stay
   open. Closing the pane ends the agent. If the close is blocked or fails while
   the desk is still unchanged, Agent Ops removes the sleeping tab. Once the desk
   sleeps, Agent Ops marks the sleep request done, so the next start does not see
   it.
6. Run `agent-ops desks wake DIVISION` to start a desk by hand. It also needs an
   orchestrator session. For a desk with no workspace it prints `stopped` and
   exits 1; start that desk with `agent-ops oversee DIVISION`.
   `agent-ops divisions resume DIVISION` also wakes the desk when it lifts a pause.

Work producers start a sleeping desk at once, with no wait for any timer:

- Any new handoff starts it after it is queued. That covers `agent-ops handoff add`
  and an owner answer or question review that `agent-ops decisions` routes to the
  division.
- `agent-ops handoff deliver` starts it before it queues the inbox notice.
- `agent-ops message TARGET --kind wake` starts it before it queues the message.
  Only `--kind wake` does. A default or `followup` message cannot find a
  sleeping desk's pane, so it is held for retry and the desk stays asleep.
- `agent-ops brief add` starts a sleeping desk and queues a deduplicated canonical
  division inbox pointer notice for any `decision` or `blocker` brief, a failed
  gate, a hold, a `--work action` brief, or an untagged worker result brief: one
  with `--run` that is neither a passed gate nor `--work history`. It wakes idle
  leads immediately and retries once a busy lead becomes idle. A brief filed by
  that same division lead does not queue a new inbox notice on its own desk.
- A quiet result does not wake the desk. A quiet result is an `info` brief with
  no hold and no `--work action` that is a passed gate or a `--work history`
  result. It stays in the brief ledger, and `tick-dispatches` auto-acknowledges
  its notice once the dispatch merges.
- `agent-ops tick-dispatches` queues deduplicated division inbox pointer notices for `merged`, `conflict`, `failed`, and `held` dispatch outcomes and flushes owed pointers.
- `agent-ops desks sleep` with no division named flushes owed pointers before it looks for idle desks.
- Single-run `agent-ops tick --wake` passes queue inbox pointer wakes and flush owed pointers.
- Legacy `agent:<desk>` division inbox queues are canonicalized to the division inbox, and legacy desk pointers flush automatically.

An idle leader can receive a ready-work notice while a worker is running. The
dispatch command still checks capacity when the leader launches work. A
ready-work hold covers the item IDs from its notice. Removing a covered item
does not wake the leader. A new uncovered item can trigger a notice.

If a wake stopped during startup, the next wake can resume after confirming the replacement
desk. It can retry a missing replacement when the sleep marker is still present.

The started desk reads `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/prompts/<agent>.md`, whose
Startup Snapshot includes the prior handoff note and the pending handoffs.

## Settings

Set the idle time in `${XDG_CONFIG_HOME:-$HOME/.config}/agent-ops/config.toml`:

```toml
[desks]
sleep_after_minutes = 20
sleep_timer = true   # an install turns the timer on
```

The default is 20 minutes. `plugin/systemd/agent-ops-desk-sleep.timer` runs
`agent-ops desks sleep` every 5 minutes. A pass that names no divisions first
types owed inbox pointers into desks that are awake and idle, so a message that
woke a desk reaches it even while the dispatcher tick is off. `--dry-run` types
nothing. For a paused division this pass types only pause and resume notices and
messages sent with `agent-ops message --kind wake`, plus the sleep request of an
idle desk; other work stays owed until
[`divisions resume`](division-pause.md). Workers of a paused division are not
held. A wake message sent to a paused desk that is awake delivers its held work
with it. With `sleep_timer = true`,
an install turns it on unless it was disabled. An install with `--cli-only` does not. Use
`./install.sh --enable-desk-sleep` or `./install.sh --disable-desk-sleep` to
change it at any time. Both check that systemd reports the new state.

## Events

Each sleep and wake goes to
`${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/events.jsonl`:

| Event | Fields |
| --- | --- |
| `desk-sleep` | `division`, `agent`, `host` (agent kind, such as `claude`), `rss_kib` (RAM freed), `idle_s` |
| `desk-wake` | `division`, `agent`, `reason`, `action`, `latency_s`, `slept_s`, `rss_kib` |
| `desk-sleep-skipped` | `division`, `reason` |
| `desk-wake-failed` | `division`, `reason`, `error` |

`rss_kib` sums resident memory over the processes Herdr lists in the desk pane's
foreground.
`desk-sleep-skipped` records a handoff request refusal or a missing note after
the wait. Other reasons appear in the command's output. For timer runs, read it with
`journalctl --user -u agent-ops-desk-sleep`.

## Gotchas

- Only the question a desk is asking now blocks sleep. Decision briefs that wait
  on the owner do not, or no desk would ever sleep.
- Sleeping happens under the same leader lock that starting uses. If a handoff
  or message arrives while the desk closes, the desk starts again at once.
- The older 2-hour sleep in `agent-ops oversee --rotate` is unchanged and does
  not use these checks. It retires by 2027-01-13.

## Verification

- `plugin/tests/test_desks.py` covers each blocking condition, the handoff
  request and wait, closing with a fake Herdr and `/proc`, waking, wake on
  `handoff deliver` and on a routed owner answer, and the producer hooks. Its
  fake workspace has a sibling tab, and sleeping closes only the desk's pane.
- On 2026-12-22 step 5 was checked against `desk_close.py` and these tests. No
  live desk was slept for that check.
