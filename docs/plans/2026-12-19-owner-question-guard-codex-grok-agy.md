---
kind: plan
status: partial
created: 2026-12-19
last_verified: 2026-12-22
---

# Extend the owner question guard to Grok, Codex and agy

Grok, Codex and agy leaders, staff and workers are now checked in observe mode: a question outside the ledger is logged and still shown. Isolated proofs on 2026-12-22 showed that agy 1.6.2 and Grok 2.0.25 fire the shipped hook for their question tool and honor its refusal. Only Claude can present a question with its decision ID. The other hosts route to the decision queue. The plan stays partial because two checks need the owner and enforcement needs real observe traffic. See [what remains](#what-remains).

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** adding a host to the owner question guard, changing `QUESTION_TOOLS` or `UNCOVERED_HOSTS`, or proving a host's question tool can be denied.
- **Search terms:** owner question guard, QUESTION_TOOLS, UNCOVERED_HOSTS, ask_user_question, request_user_input, ask_question, metadata.source, decision ID carrier, PreToolUse deny, agy hooks.json, observe mode.

## How the guard treats each host

`plugin/scripts/agent_ops/guards_question.py` holds the tables. `QUESTION_TOOLS` lists tools that can carry a decision ID: Claude's `AskUserQuestion` and Codex's `request_user_input`. `_ROUTED` lists tools that cannot, or are not proven to: agy's `ask_question`, Grok's `ask_user_question` and Codex's async variants. A routed question from a leader or staff session is told to use `agent-ops decisions route-question`. A worker is told to file a brief.

Routed checks use the `owner_question_route` mode key, Grok workers use `owner_question_grok`, and Codex's direct tool uses `owner_question_codex`. All three default to `observe`. `UNCOVERED_HOSTS` still names agy, Codex and Grok, because an observed question is not a refused one.

## What each host offers

The agy and Grok rows were tested on 2026-12-22. The Codex row comes from the replayed 0.177.3 payload in `test_guards_question_codex.py`.

| Host | Version | Question tool in the hook | Refusal honored | Decision ID in the hook payload | Path in use |
| --- | --- | --- | --- | --- | --- |
| agy | 1.6.2 | `ask_question` | Yes | Impossible: agy rejects `metadata` and `questions[].id` before the hook runs | Routed, observe |
| Grok | 2.0.25 | `ask_user_question` (the model sees `AskQuestion`) | Yes | Yes, in `questions[].id`; not proven to stay off screen | Routed, observe |
| Grok | 1.0.100 | `ask_user_question` | Yes | No: `metadata.source` is dropped | Routed, observe |
| Codex | 0.177.3 | `request_user_input` | Yes | Yes, in `questions[].id`; not proven to stay off screen | Direct, observe |

### The installer removes Claude's hook file, not agy's

An earlier version of this plan said agy runs no Agent Ops hooks because `agy_host` in `scripts/install.bash` deletes `hooks/hooks.json`. That was wrong. `hooks/hooks.json` is Claude's file. agy reads only `hooks.json` at the plugin root, which the installer keeps and which registers PreToolUse with the matcher `*`. If Claude's file stays in the bundle, `agy plugin validate --strict` fails:

```text
hooks/hooks.json: never loaded: plugin hooks are read only from hooks.json at the plugin root
Error: validation failed in strict mode: 1 warning
```

The deletion therefore stays, and agy needs no reduced hook file.

### How the 2026-12-22 proof ran

Each host binary ran in a `bwrap` sandbox with a scratch `HOME`, no network, no session bus and the real home hidden. A local server stood in for the model and returned one scripted tool call. The proof used no login, no credential and no model call.

| Case | Result |
| --- | --- |
| agy, a hook file with only PreToolUse, `run_command` | Hook fired. A deny stopped the command. The same call without the deny ran it. |
| agy, the same hook, `ask_question` | Hook fired. The deny came back as `tool call denied by pre-tool hook`. |
| agy, `ask_question` with `metadata` or `questions[].id` | Rejected as `additional properties not allowed`. The hook did not run. |
| agy, the bundle the installer builds, leader | Default logs `guard-would-deny`, code `route`. Enforce logs `guard-deny` and refuses. |
| agy, the same bundle, worker | Enforce refuses with the worker message. |
| agy, the same bundle, independent session | Allowed with no event. |
| Grok, the shipped plugin and global hook, leader | Default logs `guard-would-deny`, code `route`. Enforce logs `guard-deny` and refuses. |
| Grok, the same install, worker | With `owner_question_grok` set to enforce, refuses with the worker message. |

The agy hook took a median of 130 ms per call on a question and 137 ms on a file read, over 40 calls each, at a load average near 50. Python start-up alone took 13 ms. agy already ran this hook on every tool call, so this change adds no cost.

The payloads are `plugin/tests/fixtures/agy-1.6.2-pre-ask-question.json` and `plugin/tests/fixtures/grok-2.0.25-pre-ask-user-question.json`.

### Earlier Grok findings, corrected

Review `b-20261219-2018-9c4c` read the 2.0.25 binary and found no hidden field, so this plan said no Grok build could carry an ID. That is true of the tool Grok 1.0.100 offers. In 2.0.25, sessions run on Grok's background service, which offers a different tool, `AskQuestion`, whose `questions[].id` does reach the hook. Grok leaders stay on the routed path until a test shows that ID stays off screen.

## What remains

1. **On-screen check, needs the owner.** Both proofs ran in print mode, where no question is drawn. In the terminal interface, agy first asks the user to accept its terms of service and Grok asks whether to trust the folder. An agent must not answer either. Once the owner has, show that a denied question never appears and that Grok's `questions[].id` stays off screen.
2. **Shared background services, untested.** The guard reads a session's role from the hook's environment. Several windows can share one agy server or one Grok service (`features.shared_daemon`). Hooks might then see the first window's role. Print mode cannot join either service.
3. **Enforce mode, needs real traffic.** No agy or Grok question had been logged in live use by 2026-12-22. Review the observe log before setting `owner_question_route` or `owner_question_grok` to `enforce`.

## Original order: Grok, then Codex, then agy

This section and the next two are the original design, kept for the record. The sections above replace them where they differ.

Grok goes first because it has the fewest unknowns: deny is proven and its likely carrier matches Claude's. Codex is second because deny is proven but the hook may not fire for `request_user_input`; if it does not, Codex stays uncovered and the plan says so. agy was placed last because the plan wrongly assumed it had no hooks installed.

## Change per host

For each host, once its proof passes:

1. Add the host and its tool name to `QUESTION_TOOLS` and remove it from `UNCOVERED_HOSTS`.
2. Add a per-host ID reader beside the current `metadata.source` reader. Codex reads `questions[].id`. The worker refusal and qualification logic stay shared.
3. Update the refusal text that tells the asker where to put the ID, so it names the right field for that host.
4. Ship the host in `observe` mode first, using the existing `GuardMode`. Switch to `enforce` only after the observe log shows correct decisions on real traffic.

agy needs no installer change. Its hook file already ships.

## Proof each host must pass before it joins

Run every proof in a scratch `HOME` with this branch installed, never in the owner's live session. Each proof must show five things:

1. The PreToolUse hook fires for the host's question tool, and the captured payload names the tool.
2. A deny from the guard is honored: the question never reaches the screen.
3. The hidden ID survives into the hook payload in the expected field.
4. The ID is not shown to the person on screen.
5. A dispatched worker's question is refused with the worker message.

Status on 2026-12-22, for the versions tested above:

| Proof | agy | Grok |
| --- | --- | --- |
| 1. Hook fires for the question tool | Met | Met |
| 2. Refusal honored | Met in print mode; on screen untested | Met in print mode for 2.0.25; on screen for 1.0.100 |
| 3. Hidden ID survives | Cannot be met | Met on 2.0.25 |
| 4. ID stays off screen | Not applicable | Untested |
| 5. Worker refused | Met | Met |

A host that cannot meet proofs 3 and 4 uses the routed path, which needs only 1, 2 and 5.

Save each captured payload as a test fixture. Unit tests replay these payloads through `owner_question_reason`, so they need no host binary.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation budget per host is no new module, no service, no wire format, no new layer, and about 150 lines: 20 for the table entry and per-host ID reader in `guards_question.py`, 10 for refusal text, and 120 for fixture-replay tests. agy needed no installer code.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Changes stay in `guards_question.py` and `install.bash`. |
| New external services or daemons | 0 | 0 | 0 | The guard runs in the existing PreToolUse hook. |
| New protocols or wire formats | 0 | 0 | 0 | Reuses each host's own hook payload and the existing deny output. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One per-host lookup beside the existing table. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

not needed: the guard reads host hook payloads that only Agent Ops sees, and the decision logic already exists in `guards_question.py`. No library knows these hosts' question tool payloads.

## Out of scope

This plan adds no new guard, no new brief type and no change to Claude's behavior. It does not decide whether agy should get the full Agent Ops hook set; only the question guard hook is in scope.
