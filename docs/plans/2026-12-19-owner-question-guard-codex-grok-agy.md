---
kind: plan
status: partial
created: 2026-12-19
last_verified: 2026-12-21
---

# Extend the owner question guard to Grok, Codex and agy

The owner question guard already runs on every host, but it only acts on Claude's `AskUserQuestion`. Extending it is mostly a matter of adding each host's question tool to `QUESTION_TOOLS` and teaching the guard where that host hides the decision ID. Each host joins only after an isolated proof shows its hook fires, its deny is honored and the hidden ID survives. Add Grok first, then Codex, then agy. This plan is the design only; implementation is a separate dispatch.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** adding a host to the owner question guard, changing `QUESTION_TOOLS` or `UNCOVERED_HOSTS`, or proving a host's question tool can be denied.
- **Search terms:** owner question guard, QUESTION_TOOLS, UNCOVERED_HOSTS, ask_user_question, request_user_input, ask_question, metadata.source, decision ID carrier, PreToolUse deny, agy hooks.json, observe mode.

## What limits the guard to Claude today

One table limits the guard. `plugin/scripts/agent_ops/guards_question.py` sets `QUESTION_TOOLS = {"claude": "AskUserQuestion"}` and lists `agy`, `codex` and `grok` in `UNCOVERED_HOSTS`. `owner_question_reason` returns early when the host's entry does not match the tool. Everything after that check is host-neutral: role lookup, the worker refusal, qualification checks and `guards_base.decide`.

The decision ID is read from `tool_input.metadata.source` with the prefix `agent-ops-decision:`. That field is Claude's. Each new host needs its own hidden carrier, so the ID lookup must become per host.

## What each host offers

These findings come from read-only investigation `b-20261219-1655-c6dc` and were re-checked against this branch's code on 2026-12-19. Host binary facts were not re-run here.

| Host | Version | Question tool | Deny proven | Likely hidden ID carrier | Open question |
| --- | --- | --- | --- | --- | --- |
| Grok | 2.0.25, 1.0.106 and 1.0.100 across hosts | `ask_user_question`, confirmed in the 1.0.100 hook payload | Yes, for `ask_user_question` on 1.0.100 | None: the 2.0.25 schema has only `questions`, each with `question`, `header`, `options` and `multiSelect`, and no `metadata` field | No build can carry a hidden ID |
| Codex | 0.178.0 | `request_user_input`, gated by `default_mode_request_user_input` | Yes, for shell via `permissionDecision` | `questions[].id` (there is no `metadata` field) | Whether PreToolUse fires for this tool at all |
| agy | 1.6.1 | `ask_question` | No: agy has no Agent Ops hooks | Unknown | Whether its `pre_tool_hook` support works for this tool |

Grok proof, 2026-12-19, dispatch `d-20261219-2011-4f60`: the test host runs Grok 1.0.100, not 2.0.25. In a scratch `GROK_HOME`, PreToolUse fired for `ask_user_question` and a `decision: deny` was honored. But the tool schema accepts only `questions`: when told to send `metadata.source`, Grok dropped it, so no hidden ID reached the hook. Grok stays uncovered until a build carries a hidden field. The captured payload is `plugin/tests/fixtures/grok-1.0.100-pre-ask-user-question.json`.

Review `b-20261219-2018-9c4c` checked the 2.0.25 binary too: its `AskUserQuestionInput` has only `questions`, and every field inside is shown on screen, so upgrading does not help. Grok is therefore covered for dispatched workers only, which needs no ID. `WORKER_ONLY_TOOLS` in `guards_question.py` lists it. Its refusals use their own mode key, `owner_question_grok`, which defaults to `observe`, so the Claude `owner_question` mode never applies to Grok. Leader and staff questions on Grok pass with no event, and Grok stays in `UNCOVERED_HOSTS`, so the garden note still says leaders are not covered. Covering Grok leaders needs a new design, such as matching a pre-registered decision on session and question text.

agy needs more work than the others. The binary supports `pre_tool_hook`, but `scripts/install.bash` (`agy_host`) deletes `hooks/hooks.json` from the staged bundle, so agy runs no Agent Ops hooks. `hosts.render` already emits `decision: deny` for agy, so the output side is ready once hooks are installed.

## Order: Grok, then Codex, then agy

Grok goes first because it has the fewest unknowns: deny is proven and its likely carrier matches Claude's. Codex is second because deny is proven but the hook may not fire for `request_user_input`; if it does not, Codex stays uncovered and the plan says so. agy is last because it first needs hooks installed at all, which changes what runs in every agy session and must be proven on its own.

## Change per host

For each host, once its proof passes:

1. Add the host and its tool name to `QUESTION_TOOLS` and remove it from `UNCOVERED_HOSTS`.
2. Add a per-host ID reader beside the current `metadata.source` reader. Codex reads `questions[].id`. The worker refusal and qualification logic stay shared.
3. Update the refusal text that tells the asker where to put the ID, so it names the right field for that host.
4. Ship the host in `observe` mode first, using the existing `GuardMode`. Switch to `enforce` only after the observe log shows correct decisions on real traffic.

For agy only, step 0 is to stop deleting `hooks/hooks.json` in `install.bash`, or install a reduced hooks file that carries just the PreToolUse guard. That is a separate change with its own isolated install test, because it adds hooks to every agy session.

## Proof each host must pass before it joins

Run every proof in a scratch `HOME` with this branch installed, never in the owner's live session. Each proof must show five things:

1. The PreToolUse hook fires for the host's question tool, and the captured payload names the tool.
2. A deny from the guard is honored: the question never reaches the screen.
3. The hidden ID survives into the hook payload in the expected field.
4. The ID is not shown to the person on screen.
5. A dispatched worker's question is refused with the worker message.

Save each captured payload as a test fixture. Unit tests replay these payloads through `owner_question_reason`, so they need no host binary.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation budget per host is no new module, no service, no wire format, no new layer, and about 150 lines: 20 for the table entry and per-host ID reader in `guards_question.py`, 10 for refusal text, and 120 for fixture-replay tests. agy adds about 30 lines in `install.bash` for its hooks file.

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
