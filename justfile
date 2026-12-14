set shell := ["sh", "-eu", "-c"]
set positional-arguments

default:
    @just --list --unsorted

install *args:
    ./install.sh "$@"

[doc("Preview bounded Agent Ops cleanup. Pass --apply to delete.")]
clean *args:
    #!/bin/sh
    set -eu
    apply=0
    for arg in "$@"; do
        if [ "$arg" = "--apply" ]; then
            apply=1
        fi
    done
    if [ "$apply" -eq 1 ]; then
        plugin/scripts/agent-ops clean --keep-done "$@"
    else
        plugin/scripts/agent-ops clean --dry-run --keep-done "$@"
    fi

# agent-practice-builds: pytest
[doc("Run the Agent Ops pytest suite or pass pytest selectors.")]
test *args:
    uv run --locked pytest "$@"

lint:
    uv run --locked ruff check plugin/scripts plugin/hooks plugin/tests tests/codex_rollout_smoke.py tests/oversee_wake_smoke.py
    uv run --locked ruff format --check plugin/scripts plugin/hooks plugin/tests tests/codex_rollout_smoke.py tests/oversee_wake_smoke.py
    shfmt -d install.sh scripts/install.bash plugin/hooks/grok/install_grok_hooks.sh tests/install-smoke.bash scripts/legion-workspace.bash tests/legion-workspace.bash scripts/ci-macos.bash
    shellcheck install.sh scripts/install.bash plugin/hooks/grok/install_grok_hooks.sh tests/install-smoke.bash scripts/legion-workspace.bash tests/legion-workspace.bash scripts/ci-macos.bash

typecheck:
    cd plugin && uv run --project .. --locked basedpyright scripts hooks

docs:
    agent-practice-docs check --strict

agent-practice-sprawl *args:
    agent-practice-sprawl check --strict --no-update "$@"

test-install:
    bash tests/install-smoke.bash

test-legion-workspace:
    bash tests/legion-workspace.bash

[doc("Run Layer 3 end-to-end installer smoke tests.")]
smoke: test-install

[doc("Replay a native Codex rollout across open, resumed and fresh sessions in a disposable Herdr server.")]
smoke-codex-rollout previous candidate *args:
    uv run --locked python tests/codex_rollout_smoke.py "$@"

# agent-practice-builds: mutate-py
[doc("Run diff-scoped Python mutation testing with mutmut (pass selectors or paths).")]
mutate-py *args:
    mkdir -p mutants && ln -sfn ../plugin/tests mutants/tests && ln -sfn ../plugin/scripts mutants/scripts && ln -sfn ../plugin/hooks mutants/hooks
    cd plugin/scripts && uv run --project ../.. --locked mutmut run "$@"

[doc("Run mutation testing (standalone; kept out of ci).")]
mutate *args: (mutate-py args)

ci:
    @if [ ! -d /mnt/build-scratch ]; then exec just ci-checks; fi; \
    TMPDIR=$(mktemp -d /mnt/build-scratch/ao-ci.XXXXXXXX); \
    export TMPDIR; \
    trap 'rm -rf "$TMPDIR"' EXIT; \
    trap 'exit 129' HUP; \
    trap 'exit 130' INT; \
    trap 'exit 143' TERM; \
    just ci-checks

[private]
ci-checks: lint typecheck test test-install test-legion-workspace docs agent-practice-sprawl

[doc("Run ci.yml's macos-latest job in the SimBox macOS guest: Intel macOS, not arm64, and only while the owner is logged in. Leaves it running; pass --stop to shut it down.")]
ci-macos *args:
    scripts/ci-macos.bash "$@"

# Inspection recipes. They only read: run state, Herdr panes, briefs and logs.

[doc("Run this checkout's agent-ops CLI with any subcommand, such as: just ops units check")]
ops *args:
    @./plugin/scripts/agent-ops "$@"

[doc("Show one run's status, or every live run, then every Herdr agent and its state.")]
run-status *id:
    @./plugin/scripts/agent-ops status "$@"
    @echo "--- herdr agents ---"
    @herdr agent list | jq -r '.result.agents[] | [.name, .agent, .agent_status, .pane_id, .cwd] | @tsv'

[doc("Print Herdr's workspaces, their tabs and each tab's panes, with agent names and states.")]
herdr-layout:
    #!/usr/bin/env bash
    set -euo pipefail
    jq -rn \
        --argjson ws "$(herdr workspace list)" \
        --argjson tabs "$(herdr tab list)" \
        --argjson panes "$(herdr pane list)" \
        --argjson agents "$(herdr agent list)" '
        ($agents.result.agents | map({key: .pane_id, value: .name}) | from_entries) as $names
        | $ws.result.workspaces[] as $w
        | "\($w.number) \($w.label) [\($w.workspace_id)] \($w.agent_status)",
          ($tabs.result.tabs[] | select(.workspace_id == $w.workspace_id) as $t
           | "  \($t.label) [\($t.tab_id)] \($t.agent_status)",
             ($panes.result.panes[] | select(.tab_id == $t.tab_id)
              | "    \(.pane_id) \($names[.pane_id] // .agent // "shell") \(.agent_status // "-") \(.cwd)"))'

[doc("List overseer sessions with their panes and start, nudge and activity times in local time.")]
oversee-sessions:
    #!/usr/bin/env bash
    set -euo pipefail
    state="${AGENT_OPS_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops}"
    jq -r '
        def t: if . then floor | strflocaltime("%m-%d %H:%M") else "-" end;
        to_entries[]
        | [.key, .value.pane_id, "started \(.value.started_at | t)",
           "nudged \(.value.nudged_at | t)", "active \(.value.active_at | t)"]
        | @tsv' "$state/oversee-sessions.json"

[doc("List open division briefs; pass --division NAME, --all or --json.")]
briefs *args:
    @./plugin/scripts/agent-ops brief list "$@"

[doc("Show recent logs of the agent-ops systemd user services; pass a since time such as 6h.")]
service-logs since="2h":
    @journalctl --user --no-pager --since "-$1" \
        -u agent-ops-tick.service -u agent-garden.service \
        -u agent-oversee-rotate.service -u agent-oversee-startup.service
