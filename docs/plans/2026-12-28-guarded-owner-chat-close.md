---
kind: plan
status: draft
created: 2026-12-28
last_verified: 2026-12-28
---

# Close idle owner chats only through Herdr's guarded close

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** implementing owner-chat sleep, calling Herdr `pane.close_if_idle`, or
  reading the `pane_close_if_idle` server capability from Agent Ops.
- **Search terms:** guarded close, close_if_idle, pane_close_if_idle, owner chat sleep,
  herdr_guarded_close, draft absence, content_seq, input_seq, preview-only.
- **Source:** handoff `h-20261228-1852-048e`; scope review `b-20261228-2015-646e`; Herdr
  capability handoff `h-20261228-2112-caad`; original design `b-20261224-2011-3f6b`; Herdr
  `local/integration` commit `4a0f8d5429215be27c459582dc15bfc51df5e735`.

## Goal

The desk timer will close an idle standing owner chat only through Herdr's
`pane.close_if_idle`, and only when the running Herdr server reports
`capabilities.pane_close_if_idle == true` in its ping reply. On any other server it previews
and closes nothing. Agent Ops never falls back to plain `pane close` for a chat.

This plan covers the client in Agent Ops. It changes no production code, installs nothing on
the live host and closes no pane. The live timer path stays disabled until a Herdr build that
contains 4a0f8d54 is installed through the normal release gate.

## What Herdr 4a0f8d54 provides

The source was read at `4a0f8d5429215be27c459582dc15bfc51df5e735` on `local/integration`.
It is a merge of `d72e4c9f` onto `5de389e9`. It changes 8 files and adds 107 lines.

- `src/api/schema/server.rs`: `ServerCapabilities` gains
  `#[serde(default)] pub pane_close_if_idle: bool`. A reply from an older server that leaves
  the field out parses as `false`.
- `src/api/server.rs`: `default_capabilities()` sets `pane_close_if_idle: true`. Every ping
  reply from this build carries it.
- `src/cli/status.rs`: `herdr status` JSON also shows the field.
- `docs/next/api/herdr-api.schema.json`: the field is a boolean with `default: false`.
- Tests: `legacy_pong_without_pane_close_if_idle_negotiates_false`,
  `new_server_capabilities_serialize_pane_close_if_idle`, and the headless test
  `headless_api_ping_advertises_pane_close_if_idle`, which pings a real API socket.

The guarded method itself landed earlier, at `5de389e9`. Its parameters are `pane_id`,
`terminal_id`, `revision`, `content_seq` and `input_seq`. The check is in
`src/app/api/panes.rs` (`check_pane_close_if_idle`). It refuses with one of these codes:

| Code | Cause |
| --- | --- |
| `pane_not_found` | The pane ID does not parse or has no metadata. |
| `terminal_mismatch` | `terminal_id` differs. |
| `pane_focused` | The pane is focused in the server, or an attached client focuses it (`client_views.rs`). |
| `pane_not_idle` | The agent state is not `Idle`, or the pane has no running terminal. |
| `pane_changed` | `revision`, `content_seq` or `input_seq` changed. The comparison runs under the content write lock. |
| `confirmation_required` | The close would close a worktree group (`close_pane`). |

A passing check arms the pane's close gate, which holds PTY output until teardown. Any close
error disarms the gate, and the held output is then written.

`pane.get` and `pane.list` fill `content_seq` and `input_seq` (`src/app/creation.rs`).
Subscription events leave them `None`. The `herdr` CLI has no close-if-idle subcommand, so the
client must send the request over the Unix socket.

## The capability check uses the ping reply alone

The scope review `b-20261228-2015-646e` asked for a three-part probe because no capability
flag existed: the bundled schema, integer sequences from `pane get`, and a matching ping
version. The ping flag now answers the question for the running server, so the client drops
the other two probes.

The client sends `{"method":"ping"}` on the server's socket. It treats the server as supported
only if `result.capabilities.pane_close_if_idle` is the JSON literal `true`. A missing
`capabilities` object, a missing field, `false`, a string, a number or `null` all mean
unsupported. The client never reads the CLI's bundled schema for this, because that schema
describes the CLI binary, not the running server. It never probes by sending
`pane.close_if_idle`.

`pane get` must still return integer `content_seq` and `input_seq`. That check is part of the
observation, not a capability probe. A missing sequence means hold.

## How the client proves no draft exists at the observed tokens

`input_seq` equality proves only that no input arrived after the observation. It does not
prove that no draft was typed before it. So the client ties draft absence to the exact tokens
it sends:

1. Ping the server and require `pane_close_if_idle == true`.
2. `pane.get` the target. Record `terminal_id`, `revision`, `content_seq` (A) and `input_seq`.
   Hold if `content_seq` is odd, because a write is in progress.
3. Read the visible screen with `desk_screen.read_screen`. Hold unless it reports no draft, no
   question or blocking dialog, and a readable screen.
4. `pane.get` the target again. Hold unless `terminal_id`, `revision`, `content_seq` and
   `input_seq` all equal step 2.
5. Send `pane.close_if_idle` with the values from step 2.

The screen read in step 3 therefore describes the pane at exactly the tokens Herdr checks in
step 5.

## When the client stays awake

The client keeps the chat awake in each case below. None of them leads to a plain close.

- The server is unsupported: preview only.
- The pane is focused, busy, working in the background or blocked.
- Input is queued or work is pending: `input_seq` changed, or the chat has pending work in
  Agent Ops state.
- The screen shows a draft, a question or blocking dialog, or cannot be read.
- Identity or session is missing: no exact join of chat subject, configured workspace,
  interactive record, and Herdr workspace, tab, pane, agent and process.
- The owner has placed a hold on the chat.
- A lifecycle check fails: the subject is not a local standing division or subdivision chat,
  there is no proven native transcript, the launch settings cannot be replayed, or the
  per-subject lock is held by an open or another sleep.
- Herdr returns any refusal code, or the socket fails or times out.

After any refusal or socket error, the client rolls the pending receipt back to its
pending/reconcile state, the same way `desk_close.py` rolls back a desk close it could not
confirm. It then reports the code.

## Files the implementation may write

This is the reviewed write set from `b-20261224-2011-3f6b`, plus the client leaf that
`b-20261228-2015-646e` added. None of the new files exists at `85129cb`.

1. `plugin/scripts/agent_ops/herdr_guarded_close.py` (new): the ping capability check, the
   token-bound observation and the socket call.
2. `plugin/tests/test_herdr_guarded_close.py` (new)
3. `plugin/scripts/agent_ops/owner_chat_sleep.py` (new)
4. `plugin/scripts/agent_ops/owner_chat_resume.py` (new)
5. `plugin/tests/test_owner_chat_sleep.py` (new)
6. `plugin/scripts/agent_ops/desk_cli.py`
7. `plugin/scripts/agent_ops/chat.py`
8. `plugin/scripts/agent_ops/chat_cli.py`
9. `plugin/scripts/agent_ops/chat_owner.py`
10. `docs/features/desk-sleep.md`
11. `agent-practice-sprawl.toml`

`desk_close.py` stays unchanged in this slice. `desk_close.py` and owner-chat sleep can share
`herdr_guarded_close` later. The socket request follows the existing `AF_UNIX` pattern in
`oversee_target.move_workspace`, but `oversee_target.py` is not edited.

## Charter

- New module `agent_ops.herdr_guarded_close`: owns the ping capability check, the two-read
  observation, the guarded socket request and refusal parsing. It does not choose targets or
  write receipts. It imports `agent_ops.desk_screen` for the screen read and the JSON helpers
  `oversee_target` already uses. Its consumers are `agent_ops.owner_chat` and, later,
  `agent_ops.desk_sleep`. It is tested by `plugin/tests/test_herdr_guarded_close.py`.
- New module `agent_ops.owner_chat` (`owner_chat_sleep.py`, `owner_chat_resume.py`): the
  lifecycle leaf from `b-20261224-2011-3f6b`. It picks targets, holds the per-subject lock,
  writes receipts and the placeholder, and resumes. The design ceiling is 450 nonblank source
  lines, with a separate 350-line test charter for `plugin/tests/test_owner_chat_sleep.py`.
  These ceilings come from the design, not from measured code. Remeasure before asking for
  approval.
- `agent_ops.desks` (`desk_cli.py`) and `agent_ops.chat` gain only a thin call into
  `agent_ops.owner_chat` and its declared edges. No unrelated budget changes and no new
  dependencies.

Declare each new module's `tests` and `consumers` entries so a change runs only its own tests
and its declared consumers' tests.

## Implementation unit

One build unit, `guarded-owner-chat-close`, writes the 11 files above. It lands behind a
disabled live path: the timer runs the chat pass in preview until Herdr with 4a0f8d54 is
installed through the release gate.

The cleanup timer rollout `h-20261228-1832-0cc9` that this work waited on is complete.

### Overlap with pane-only worker retirement

The plan
[2026-12-28-pane-only-worker-retirement.md](2026-12-28-pane-only-worker-retirement.md)
is separate work and stays separate. Its write set shares only `agent-practice-sprawl.toml`
with this plan. No `.py` file overlaps. When both units are built, serialize only their charter
edits: whichever lands second rebases its `agent-practice-sprawl.toml` change onto the first.
The rest of each unit can proceed in parallel.

## Proofs

### Unit tests with a fake runner and a fake socket

`plugin/tests/test_herdr_guarded_close.py` runs against a fake `herdr` runner and a fake Unix
socket server in a temporary directory. These are the exact inputs and refusals from
`b-20261228-2015-646e`, adjusted so the ping flag replaces the three-part probe.

- Ping replies: `pane_close_if_idle` is `true` (supported); `false`, absent, `"true"`, `1`,
  `null`, or the whole `capabilities` object absent (each preview-only, and no
  `pane.close_if_idle` request is sent).
- Observation: an odd `content_seq` at the first read; missing `content_seq` or `input_seq`;
  each of `terminal_id`, `revision`, `content_seq` and `input_seq` changing between the two
  reads (each a hold, no close sent).
- Draft: a draft that appears between the two reads, which also moves `input_seq`; a draft
  already present at the first read with unchanged tokens; a question; an unreadable screen
  (each a hold).
- Refusals: each of `pane_not_found`, `terminal_mismatch`, `pane_focused`, `pane_not_idle`,
  `pane_changed` and `confirmation_required` leaves the chat awake and the receipt rolled back.
- Socket: connect refused, timeout, a closed connection, and an unreadable reply (each a hold
  and rollback).
- No fallback: across every case above, the fake runner records no `pane close` call.

`plugin/tests/test_owner_chat_sleep.py` keeps the test plan from `b-20261224-2011-3f6b`:
exact scope, division aliases and subdivisions, stale or ambiguous IDs, each hold state, owner
hold, idle clock resets, dry runs with no writes, failure at each receipt, placeholder, exit and
resume step, concurrent open and timer retries, and the same transcript, flags, cwd and
environment after wake.

### A disposable Herdr 4a0f8d54 server

Build Herdr 4a0f8d54 into a scratch prefix. Run it as a disposable server with its own socket
and state directory. Never use `/opt/herdr-local`, `/usr/local/bin/herdr` or the live server.
Point the client at the scratch socket and check:

- Ping reports `pane_close_if_idle: true`, and an idle, unfocused scratch pane with no draft
  closes.
- A draft typed before the observation: the client holds and sends no close.
- Input typed during the guard: Herdr refuses with `pane_changed`.
- Focus from an attached client: Herdr refuses with `pane_focused`.
- An active turn: Herdr refuses with `pane_not_idle`.
- The live install: the installed
  `0.9.5-local.user-manager.2-3a538d1a420c` server has no `pane_close_if_idle` field, so the
  client stays preview-only. This check is a read-only ping against a copy of that binary run
  as its own scratch server.

Record each command, its socket path, and the result in the gate brief.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 2 | 2 | 0 | `agent_ops.herdr_guarded_close`, added by review `b-20261228-2015-646e`, and `agent_ops.owner_chat`, from design `b-20261224-2011-3f6b`. Both keep `desks` and `chat` thin. |
| New external services or daemons | 0 | 0 | 0 | Runs inside the existing desk timer pass. |
| New protocols or wire formats | 0 | 0 | 0 | Uses Herdr's existing socket API: `ping`, `pane.get` and `pane.close_if_idle`. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One leaf that sends three socket requests. |
| New lines | 800 in `owner_chat` charters | ≤ 800 | 0 | Design ceilings of 450 source and 350 test lines for `owner_chat`. The size of `herdr_guarded_close` is measured at implementation and must fit a charter set then. |

## Library search

not needed: the standard library `socket` and `json` and the existing `desk_screen` reader
cover every request and check this plan uses.

## Not in scope

- Any production code change in this dispatch.
- A live Herdr install, a release, or closing any live pane.
- Edits to `desk_close.py` or `oversee_target.py`.
- Changes to the pane-only worker retirement work.
