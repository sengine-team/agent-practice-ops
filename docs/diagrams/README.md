---
kind: reference
status: active
created: 2026-12-06
last_verified: 2026-12-06
---

# Agent Runs diagrams

Two pictures show how the plugin is split and how one hook event is judged. Each `.puml` file is the source, and its `.png` sits beside it. Render both again with `plantuml -tpng docs/diagrams/*.puml` after the code they follow changes.

## Agent Index

- **Kind:** reference
- **Status:** active
- **Read when:** placing a new agent_runs file, checking which module may import which, or tracing why a hook call paused or ended a run
- **Search terms:** agent_runs modules, may_import, C4 component, stop rules, decide, pause, wrap-up, deadline

## The seven modules and their allowed imports

[modules.puml](modules.puml) is a C4 component picture of the plugin. It shows the seven `agent_runs` modules, the `agent-runs-hooks` entry files, and every import one module makes into another. The edges follow each module's `may_import` list in [agent-practice-sprawl.toml](../../agent-practice-sprawl.toml), and `agent-practice-sprawl check` reports the same edges. [Decision record 0002](../adr/0002-split-agent-runs-into-seven-modules.md) explains the split.

![The seven agent_runs modules](modules.png)

## How one hook event is judged

[stop-rules.puml](stop-rules.puml) is an activity picture of `decide` in `plugin/scripts/agent_runs/decide.py`. The hook calls `decide` once for each host event, such as a tool call or a turn end. `decide` answers allow, pause, wrap up or end. A pause lets the agent read but blocks its other tool calls until the owner resumes the run. Wrap up gives the agent 15 minutes to write its report.

The checks run in the order the picture shows:

1. An ended run always ends.
2. A paused run allows turn ends, reads, and writes to the run report, and pauses anything else. Past the deadline with the deadline rule enforced, this check is skipped. In the live hook a paused run never reaches `decide`, so it stays paused until the owner resumes or ends it.
3. An owner prompt is always allowed.
4. Past the deadline with the deadline rule enforced, the deadline rule alone decides: wrap up for the first 15 minutes, then end.
5. Otherwise every stop rule that fired is collected. Each rule is set to enforce or observe in the owner's settings. The strongest enforced action wins: end, then pause, then wrap up. A rule set to observe never changes the answer; the decision only names it.

![The stop rules for one hook event](stop-rules.png)
