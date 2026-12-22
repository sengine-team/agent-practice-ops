# Decision queue reference for `oversee`

The [oversee skill](../SKILL.md) links here from step 3 of "How both desks work the decision queue". Read this before recording a scoped Sprawl grant or clearing expired Monitor records.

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
