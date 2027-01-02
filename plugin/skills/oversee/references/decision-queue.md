# Decision queue reference for `oversee`

The [oversee skill](../SKILL.md) links here from "How both desks work the decision queue". Read this for full `agent-ops decisions` CLI flag grammar, scoped Sprawl grants, interactive `--owner-said` overrides, and expired Monitor cleanup.

## Queue discovery, qualification, and authority flags

- **Discover and recover active question:**
  - `agent-ops decisions scan` — discover open decision briefs and Herdr dialogs.
  - `agent-ops decisions next` — recover the active, qualified owner question (ID and revision).
- **Pre-escalation evidence record:** Before escalating a decision brief or dialog, record who checked it, exact old and new terms, verified evidence, recommendation, and remaining owner choice. For a claimed approval gate, cite the exact section of the binding rule or original owner record, the action covered, and its consequence. Apply the same check when drafting a plan; an approval clause added by a plan author needs independent authority. Return unsupported gates to the owning lead.
- **Sprawl contract & remit check:** A supported CLI input or output can establish a contract even when local. For the Sprawl budget, count new protocols or wire formats relied on by independently maintained consumers; when one tool owns both format and consumers, include it in plan scope/estimates. Escalate express owner reservations, work beyond verified remit, and independent-session approval decisions.
- **Local routine disposition:**
  - The owning lead records its disposition in an info brief with expert, evidence, scope, and decision.
  - For a Sprawl dialog already in the owner queue, include the absolute repo path in the info brief and put the decision ID and exact Sprawl scope on separate lines in its summary.
  - General Staff verifies the disposition and matching scoped grant, runs `agent-ops decisions local ID BRIEF --scope SCOPE [--class CLASS]` while the dialog is current, then coordinates clearing the dialog.
- **Qualifying an owner question:**
  - Herdr questions first produce a review handoff to the owning division; an open decision brief supplies its own queue ID.
  - Command:
    ```sh
    agent-ops decisions qualify ID \
      --basis reserved-action|owner-record|binding-rule|owner-choice \
      --expert WHO --source REFERENCE --action ACTION \
      --consequence EFFECT --recommendation RECOMMENDATION \
      [--class CLASS]
    ```
    - `reserved-action`: binding policy reserves the action to the human.
    - `owner-record`: an owner record establishes the gate.
    - `binding-rule`: another binding rule establishes the gate.
    - `owner-choice`: genuine open creative/product choice (uses the base fields).
  - Return incomplete evidence to the owning lead and continue other items.
- **Claimed approval gate verification flags (on `decisions qualify`):**
  - `--lead-review REFERENCE` — owning lead's review record for the exact action.
  - `--authority FINDING` — cited check of existing lead or operator authority.
  - `--equivalent-route FINDING` — cited check of routes preserving required evidence (same inputs, scope, stamp, and separate check receipts; keep worker native permission prompts in force on every route).
  - `--disposition authorized-route` — lead verified an equivalent route within existing authority; the tick returns the action to the owning lead.
  - `--disposition division-review` — authority or route availability remains unverified, or a technical gap blocks required evidence.
  - `--disposition owner-required` — only for the remaining action covered by the binding owner basis in `--source`.
  - Unanswered legacy gates lacking a cited review go back to the owning lead. If the owner already replied, keep the reply and record it once the same dialog revision qualifies and becomes active.
- **Approval authority table and closing briefs:**
  - `agent-ops decisions authority CLASS` shows the lowest approving tier for one class (`--list` shows all rows).
  - `agent-ops decisions close BRIEF --class CLASS --evidence REFERENCE` closes a decision or blocker brief with approver evidence. Pass `--class CLASS` to `decisions qualify` or `decisions local` when known. (These checks currently run in observe mode: would-refuse logs to the garden digest and prints the reason.)
- **Reusing prior owner rulings:** Reuse an owner ruling only within its original scope and conditions (a one-off approval covers only the original action). Verify with `agent-ops decisions verify ID` and record with `agent-ops decisions answer ID ANSWER --evidence REFERENCE`.

## Presenting, tabling, and answering owner questions

- **Single active question via `oversee`:** Check active ID and revision with `agent-ops decisions next`. An authorized Claude presenter asks one multiple-choice question with `AskUserQuestion`, recommendation first, putting `agent-ops-decision:<id>` only in `metadata.source` and keeping internal IDs out of visible text.
- **Routing from clients without verified hidden metadata** (Antigravity `ask_question`, Grok, etc.):
  - Request an authorized presenter via General Staff: `agent-ops decisions route-question ID REVISION` (use `staff_choice_revision` when present, else `revision_id`).
  - Recheck both ID and revision before presenting. If no presenter is available, record a blocker and leave the question pending.
- **Pending and tabled questions:**
  - Keep the turn open while a tool question is pending; cancellation, timeout, and empty replies leave the decision unresolved.
  - When the owner holds a question until they reopen its desk: `agent-ops decisions table ID --desk DESK` so another qualified question can take the slot. Reopen later with `agent-ops decisions reopen --desk DESK`.
- **Recording answers and reusable knowledge:**
  - For reusable answers, ask the owning lead for the canonical decision or project note, link an existing verified fact when it answers the question, or use `knowledge-remember propose` for new project rules (citing the proposal alongside its target while pending).
  - File an info brief linking the owner's answer to the decision ID before routing, then run `agent-ops decisions answer ID ANSWER [--knowledge REFERENCE]`. The tick routes the answer to the owning lead and resolves a decision brief after lead acknowledgment.
  - Reuse the handoff ID on retries, track delivery separately from acknowledgment, and carry open decision IDs, answers, routing receipts, and knowledge references into rotation handoffs.

## Scoped Sprawl grants

The owning lead or General Staff records the lead's scoped grant under the standing delegation with `agent-ops decisions sprawl-grant --kind KIND --target TARGET --decision BRIEF --expert BRIEF` from the main checkout. Dispatched workers cannot run it. A refusal names the brief and what is wrong with it: severity, division, repo or a missing line. A digest grant exports nothing when the worker checkout changes more than `public`, `consumers` and `may_import`; the grant (run from that checkout with `--repo`) and `decisions sprawl-check` print a warning with the reason. Do not write `sprawl-approvals.json` by hand. The command runs the same check as the export and refuses a row it would not export. The decision brief comes from the owning division and the expert opinion is an info brief. Both name the absolute repo and carry the scope line `KIND:TARGET` on its own line. The kinds are:

- `plan-budget:<plan path>` for a plan budget overage.
- `redesign:<module>` for a charter or import-rule change.
- `limit-weakening:module.<name>.budget_lines-><N>` for raising a module's budget to at most N lines.
- `edge:<from>-><to>` for a new import between two existing modules. Sprawl receives it as `limit-weakening` lines for `module.<from>.may_import`, `module.<to>.consumers` and each `baseline:edges/<from> -> <to> : <file>` entry.
- `new-module:<module>` or `new-module:<parent>-><child>` for an expert-recommended brand-new module or structural split of any size (including `<=2,500` lines), executed directly without batching. Sprawl receives `limit-weakening:module.<child>.budget_lines` (and `limit-weakening:module.<parent>.split` for splits) until the new module lands in the main checkout; unvetted `external` dependencies on the new module still require `external-dep`.
- `capability:<module>-><cap>` for declaring a Sprawl capability that matches existing code on an existing module.
- `accepted-cap:guardrails.max_accepted-><N>` for raising `guardrails.max_accepted` when every newly added accepted edge carries an expiry `<= 90` days.
- `external-dep:<module>-><pkg>` for an expert-vetted zero-spend third-party dependency; the expert info brief must include the line `external-dep beats-custom=true license=compatible health=ok spend=0`.

Modules named by `limit-weakening`, `edge`, `capability`, `external-dep` (`<module>`), and split `new-module` (`<parent>`) must already be `[[module]]` entries in the repo's `agent-practice-sprawl.toml`. Paid charges, unvetted/incompatible-license dependencies, other guardrails/hard-limit raises, and unreviewed digest-only weakenings stay with the owner — alongside creative direction, non-preapproved live installs, external releases (normal git pushes stay lead tier), non-carved destructive actions, and external communications. Each exported line lapses once the main checkout holds the change. A budget line is withheld when the checkout goes past N, and a charter line is withheld when the checkout adds any other name to that list.

## The owner directs an interactive session

If the workspace label refuses a command the owner asked an interactive session to run, add `--owner-said "<their words>"`. It works on `decisions qualify`, `local`, `answer`, `table`, `reopen` and `withdraw`, and records the session as the actor. `sprawl-grant` does not take it.

## Expired Monitor cleanup

Route expired Monitor cleanup to the owning lead through the normal handoff. The lead verifies
the exact IDs, expired status, zero live bindings, zero workload and units, ledger-only effects,
and absence of an explicit hold. For a superseded decision brief, the lead records the findings
and disposition in an info brief. Put the decision ID and the following attestation on
separate lines once every check is verified.
`expired-monitor expired=true live-bindings=0 workload=0 units=0 effects=ledger-only hold=false`
Include the absolute repo path when the old brief came from another division. General Staff
verifies the evidence and records it with `agent-ops decisions local ID BRIEF --scope expired-monitor`.
Keep any recorded owner reply and its existing handoff. An objection to being asked gives no
instruction to end a specific record.
