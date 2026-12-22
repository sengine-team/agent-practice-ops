---
kind: architecture
status: draft
created: 2026-12-20
last_verified: 2026-12-20
---

# Full owner-question coverage for managed sessions

Route qualified owner questions through the existing decision queue and a guarded
Claude presenter. Use this path when the originating harness cannot carry or
enforce the decision ID. Allow direct native presentation on another harness only
after isolated tests prove both properties. Full coverage requires a denied or
unavailable direct question tool on every managed origin that uses the routed path.

## Agent Index

- **Kind:** architecture
- **Status:** draft
- **Read when:** reviewing full owner-question coverage or expanding managed harness support.
- **Search terms:** owner question, native schema, Grok observe, Codex request_user_input, Antigravity ask_question, decision queue, PreToolUse.

## What the blocker establishes

Blocker `b-20261220-1210-e62e` separates native question coverage from seven
ready-work acknowledgment refusals. The refusals involved two notices and matched
the recorded-evidence rule. That rule and its evidence handling stay outside this
design. The [earlier host probe plan](../plans/2026-12-19-owner-question-guard-codex-grok-agy.md)
records the original probes. Its rollout order predates the Grok schema result.

| Harness | Evidence at this checkout | Proposed path |
| --- | --- | --- |
| Claude | `AskUserQuestion` is the only fully guarded tool in the host table. It uses `metadata.source` for the decision ID. | Keep the existing guard and use this native dialog for routed presentation. |
| Grok | The 1.0.100 probe captured `ask_user_question` and showed a deny was honored. The probe report records that `metadata.source` was dropped. Review `b-20261219-2018-9c4c` found that 2.0.25 also lacks a hidden field. | Keep worker observe coverage while validating a deny for every managed role. Route lead and staff questions through the queue. |
| Codex | The 0.178.0 investigation identified `request_user_input` and candidate `questions[].id`. Shell denial was proven. Question interception, denial, and whether the ID stays off screen remain unproven. | Probe native qualification first. If the hook can deny but the carrier fails, use routed presentation. If the hook misses the tool, prove managed launch can disable it. |
| Antigravity | The 1.6.1 investigation identified `ask_question` and pre-tool support. The installer removes the staged Antigravity hook file. Hook invocation, deny behavior, and the hidden carrier remain unproven. | Test question-only hook registration in scratch. Use native qualification only after all three proofs. Otherwise prove direct-tool denial or disablement and use the queue. |

The [Grok fixture](../../plugin/tests/fixtures/grok-1.0.100-pre-ask-user-question.json)
records the accepted payload. This checkout checks only dispatched Grok workers
under `owner_question_grok`, which defaults to `observe`. In that mode, it records
would-deny events and allows the call. Grok leads and staff bypass that check, and
the coverage report still lists Grok as uncovered. The facts above come from the
recorded probes and repository inspection. This design did not replay host
binaries. [Guard code](../../plugin/scripts/agent_ops/guards_question.py) ·
[Current coverage](../features/determinism-guards.md) ·
[Installer](../../scripts/install.bash).

## The queue owns qualification and presentation

Workers file a decision brief for their lead. Leads and staff use the existing
queue to review evidence, qualify owner-tier decisions, and route the current
question to the presenter. The presenter verifies the current revision and
uses the existing Claude guard with exactly one decision ID in `metadata.source`.
It presents only the active queue item. The existing answer and receipt flow
records the owner's actual answer and returns it to the owning division.
[Decision routing](../features/decision-routing.md).

Reuse a verified managed Claude presenter. If one is unavailable, leave the
decision queued and report the delivery blocker through Oversee.

A tabled, answered, superseded, or held question stays out of presentation under
the existing queue rules.

The current Claude guard validates the decision ID. It does not enforce the
active slot, presenter identity, or displayed choices. Add a presentation claim
to the current decision row under the existing decision-store lock. Bind it to
the active decision ID, current revision, verified managed presenter session, and
exact ordered question and option content. Derive the expected content from the
reviewed decision and compare the full normalized native payload, including
headers, descriptions, and selection mode where supported. One active decision
has at most one claim. A missing session identity or mismatched claim denies
presentation.

Under the same lock, the hook rechecks eligibility and consumes the claim for one
presentation attempt before returning allow. Duplicate requests cannot consume it
again. The answer path accepts only an answer from that attempt while its decision
and revision still match. It records the answer once through the existing receipt
flow. Preserve the owner's existing direct answer path and invalidate outstanding
presentation when that answer wins.

Treat a lost hook reply as an uncertain delivery. Retry only after the existing
observation path confirms the old dialog has cleared. A process exit alone is
insufficient.

On table, supersession, or presenter loss, retire the old claim. Observe that the
prior dialog has cleared before letting another claim render. If absence cannot be
verified, keep delivery blocked and route recovery through Oversee.

Links to prior answers and receipts survive recovery.

For a host with a proven hidden field, reuse the guard's worker refusal and
owner-tier eligibility checks. The host adapter supplies the decision ID. The ask
must still come from the designated presenter for the active queue item, including
when the origin and presenter use the same harness. Treat other native calls as
requests to route through the queue.

For a routed-only host, refuse managed native calls. Direct workers to their lead,
and lead and staff to the queue. Keep the existing exemption for independent
sessions.

A session-and-question text match would require new state to bind a revision to
the exact prompt and options, handle expiry, and prevent replay. Routed
presentation can reuse the decision ID and existing answer receipts. Keep IDs out
of visible question text, headers, labels, and descriptions. Coverage here applies
to native multiple-choice tools in managed sessions. The existing routing rules
still govern free-form chat and external communication.

## Coverage requires proof at the native tool boundary

1. Use disposable homes, scratch install prefixes, and isolated panes. Record
   the exact build, launch mode, tool exposure, hook payload, response, and
   rendered result. Use synthetic decisions and answers.
2. For a direct native path, prove the question hook fires, denial prevents
   rendering, and the valid ID reaches the hook without appearing on screen.
   Replay missing, multiple, stale, unqualified, and non-owner-tier IDs.
   Verify valid presentation and answer delivery through the queue, and
   verify that workers and non-presenters cannot open a dialog.
3. For a routed path, prove denial prevents rendering for workers, leads,
   and staff, or prove the native tool is unavailable in every supported
   managed launch mode. Check fresh and resumed sessions and any mode
   transition that can expose the tool. Check the independent exemption.
   If both controls are unavailable, keep the host explicitly uncovered and
   require a covered harness for roles that need enforced coverage. A written
   routing instruction or an observe event is insufficient.
4. Replay the routed flow from brief through presenter and receipt. Cover two
   eligible items, duplicate handoff delivery, concurrent presentation attempts,
   changed prompt or options, lost hook replies, and an unavailable presenter.
   Test table and reopen, stale claims, and answers after a revision changes.
   Verify that each accepted answer reaches the owning division once and that a
   blocked item remains recoverable.
5. Start new host behavior in observe or an equivalent scratch-only check
   before enforcing it. Keep per-host evidence and report direct enforcement,
   routed enforcement, observe-only, or uncovered separately. Stop promotion
   on missing hook events, ignored denial, visible IDs, or incorrect routing.
   Roll back the affected host control and report the resulting coverage gap.
   Retain queued decisions and receipts during rollback.

## Implementation boundaries and Sprawl review

Keep host payload handling and response rendering in the existing adapters.
Keep policy in `agent_ops.guards` and qualification, active-slot selection,
and receipts with the decision queue. Use the installer only for per-host
registration and scope any Antigravity change to the required question hook.
The coverage report must reflect proven capabilities and active modes. It
must not infer enforcement from a host name or an installed hook file.

This dispatch changes documentation only. A later design or implementation
dispatch must measure the guard, hook and host adapters, installer, decision
routing, Garden coverage reporting, and their tests against
[their Sprawl charters](../../agent-practice-sprawl.toml). Start with existing
modules and interfaces.

The proposed baseline adds zero modules, packages, services, external
dependencies, or separate stores. The claim adds fields to existing decision
rows. Old rows without claims remain readable and must claim before presenting.
Review the guard's access to that decision state and any cross-module edge it
needs. Take new edges, capabilities, and budget increases to independent review
with measured deltas and obtain the applicable Sprawl grant before implementation.

Preserve the overlap order in handoff `h-20261220-1134-f2fc` and existing holds,
including the superseded-work hold recorded in `b-20261220-0053-8f71`.
Tracked design review gives no authority to lift holds, change guard modes,
install on a live host, or release.
