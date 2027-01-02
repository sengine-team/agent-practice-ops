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
    #!/usr/bin/env bash
    set -euo pipefail
    has_workers=0
    read -ra addopts <<<"${PYTEST_ADDOPTS:-}"
    for arg in ${addopts[@]+"${addopts[@]}"} "$@"; do
        case "$arg" in
        -n | -n[0-9]* | -nauto | -nlogical | --numprocesses | --numprocesses=*) has_workers=1 ;;
        esac
    done
    if ((! has_workers)) && [[ -x .venv/bin/python ]] && .venv/bin/python -c 'import xdist' 2>/dev/null; then
        export PYTEST_ADDOPTS="${PYTEST_ADDOPTS:+$PYTEST_ADDOPTS }-n ${PYTEST_WORKERS:-8}"
    fi
    if [[ -n ${OPS_CI_TMP:-} && $OPS_CI_TMP == "${TMPDIR:-}" ]]; then
        exec uv run --locked pytest "$@"
    fi
    work=
    for candidate in "${BUILD_SCRATCH_ROOT:-}" "${TMPDIR:-/tmp}" /tmp; do
        [[ $candidate == /* && -w $candidate ]] || continue
        root=$(cd -- "$candidate" && pwd -P) || continue
        (( $(printf '%s' "$root" | wc -c) <= 32 )) || continue
        if work=$(mktemp -d "$root/ao.XXXXXXXX" 2>/dev/null); then break; fi
    done
    [[ -n ${work:-} ]] || exit 1
    cleanup() {
        find "$work" -type d ! -perm -u=rwx -exec chmod u+rwx -- {} ';'
        rm -rf -- "$work"
    }
    trap cleanup EXIT
    TMPDIR="$work" uv run --locked pytest "$@"

# Use the coverage probe's Sprawl checkout, including from a linked worktree.
# An explicit executable still takes precedence. Other clones use the installed command.
[private]
_select-tests base:
    #!/usr/bin/env bash
    set -euo pipefail
    args=(test-select --base "$1" --format pytest --record-selection)
    if [[ -n "${SPRAWL_BIN:-}" ]]; then exec "$SPRAWL_BIN" "${args[@]}"; fi
    common=$(git rev-parse --path-format=absolute --git-common-dir)
    lib=${SPRAWL_LIB:-"$common/../../agent-practice-sprawl/scripts/lib"}
    if [[ -f "$lib/../agent_practice_sprawl_main.py" ]]; then
        exec python3 -I "$lib/../agent_practice_sprawl_main.py" "${args[@]}"
    fi
    exec agent-practice-sprawl "${args[@]}"

[doc("Run pytest for changes since BASE and direct consumers. Uncertain selections run the full suite.")]
test-changed base="origin/master" *args:
    #!/usr/bin/env bash
    set -euo pipefail
    base=$1; shift
    files=()
    if selection=$(just _select-tests "$base") && [[ -n "$selection" ]]; then
        mapfile -t files <<<"$selection"
    else
        files=(plugin/tests)
    fi
    exec uv run --locked pytest -q "$@" "${files[@]}"

[doc("Probe single-file pytest selection against BASE. Set SPRAWL_LIB to a current Sprawl scripts/lib if outside sibling checkouts.")]
test-selection-coverage base="HEAD^" *args:
    python3 -I scripts/selection_coverage.py --base "$@"

[private]
_selection-check:
    python3 -I scripts/selection_coverage.py --ci --base "${TEST_AGREEMENT_BASE:-HEAD^}"

[doc("Compare selected tests with one full run. Set TEST_AGREEMENT_BASE in CI to reuse the required full run.")]
test-agreement base="origin/master":
    #!/usr/bin/env bash
    set -euo pipefail
    base=$(git rev-parse --verify --end-of-options "$1^{commit}")
    head=$(git rev-parse HEAD)
    log=${TEST_AGREEMENT_LOG:-${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/test-agreement.tsv}
    mkdir -p "$(dirname "$log")"
    files=()
    selected=unrun
    verdict=full-fallback
    if selection=$(just _select-tests "$base"); then
        if [[ -n "$selection" ]]; then
            mapfile -t files <<<"$selection"
            if uv run --locked pytest -q -- "${files[@]}"; then selected=pass; else selected=fail; fi
        fi
    else
        verdict=selector-error
    fi
    if just test; then full=pass; else full=fail; fi
    if [[ $selected == pass && $full == fail ]]; then verdict=missed-failure
    elif [[ $selected == fail && $full == pass ]]; then verdict=selected-only-failure
    elif [[ $selected != unrun ]]; then verdict=agree
    fi
    [[ $(git rev-parse HEAD) == "$head" ]] || verdict=head-changed
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$head" "$base" "${#files[@]}" "$selected" "$full" "$verdict" >>"$log"
    printf 'test-agreement %s selected=%s full=%s log=%s\n' "$verdict" "$selected" "$full" "$log"
    [[ $full == pass && ( $verdict == agree || $verdict == full-fallback ) ]]

[private]
_ci-tests:
    @if [ -n "${TEST_AGREEMENT_BASE:-}" ]; then just test-agreement "$TEST_AGREEMENT_BASE"; else just test; fi

lint:
    uv run --locked ruff check plugin/scripts plugin/hooks plugin/tests scripts/selection_coverage.py tests/test_selection_coverage.py tests/codex_rollout_smoke.py tests/oversee_wake_smoke.py tests/native_replay.py tests/perf/hot_path_work.py
    uv run --locked ruff format --check plugin/scripts plugin/hooks plugin/tests scripts/selection_coverage.py tests/test_selection_coverage.py tests/codex_rollout_smoke.py tests/oversee_wake_smoke.py tests/native_replay.py tests/perf/hot_path_work.py
    shfmt -d install.sh scripts/install.bash plugin/hooks/grok/install_grok_hooks.sh tests/install-smoke.bash tests/test_agreement.bash tests/pytest-scratch.bash scripts/remote-workspace.bash tests/remote-workspace.bash scripts/ci-macos.bash scripts/ci-isolated.bash
    shellcheck install.sh scripts/install.bash plugin/hooks/grok/install_grok_hooks.sh tests/install-smoke.bash tests/test_agreement.bash tests/pytest-scratch.bash scripts/remote-workspace.bash tests/remote-workspace.bash scripts/ci-macos.bash scripts/ci-isolated.bash

typecheck:
    cd plugin && uv run --project .. --locked basedpyright scripts hooks

docs:
    agent-practice-docs check --strict

[doc("Run scoped Markdown and documentation checks with parity to just docs.")]
docs-scoped *paths:
    #!/bin/sh
    set -eu
    if [ "$#" -gt 0 ]; then
        existing=""
        for p in "$@"; do
            if [ -f "$p" ]; then
                existing="$existing $p"
            fi
        done
        if [ -n "$existing" ] && command -v markdownlint-cli2 >/dev/null 2>&1; then
            # shellcheck disable=SC2086
            markdownlint-cli2 --config .markdownlint-cli2.yaml $existing
        fi
    fi
    just docs
    agent-practice-sprawl plan-lint --root .
    just sprawl

sprawl *args:
    agent-practice-sprawl check --strict --no-update --budget-seconds 120 "$@"

# Run read-only Sprawl audit against per-language base standards and integration-point complexity.
sprawl-audit *args:
    @agent-practice-sprawl audit "$@"

[doc("Run deterministic Sprawl performance budgets.")]
sprawl-perf *args:
    agent-practice-sprawl perf --no-update "$@"

[doc("Run static test-suite audit (pass flags such as --profile audit or --exit-zero).")]
test-audit *args:
    audit-tests "$@"

test-install:
    bash tests/pytest-scratch.bash
    bash tests/test_agreement.bash
    bash tests/install-smoke.bash

test-remote-workspace:
    bash tests/remote-workspace.bash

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

[doc("Run socket and filesystem ownership tests in an offline Linux guest.")]
test-guest:
    bash scripts/ci-isolated.bash guest

[private]
_test-isolated:
    bash scripts/ci-isolated.bash suite

[doc("Run CI with the sandbox-sensitive tests in a Linux guest and all others locally.")]
ci-isolated: lint typecheck _selection-check _test-isolated test-install test-remote-workspace docs sprawl sprawl-perf

ci:
    @base="${TMPDIR:-}"; \
    if [ -z "$base" ] || [ ! -d "$base" ]; then \
        base="${BUILD_SCRATCH_ROOT:-}"; [ -d "$base" ] || base=/tmp; \
    fi; \
    TMPDIR=$(mktemp -d "$base/ao-ci.XXXXXXXX"); \
    export TMPDIR OPS_CI_TMP="$TMPDIR"; \
    trap 'rm -rf "$TMPDIR"' EXIT; \
    trap 'exit 129' HUP; \
    trap 'exit 130' INT; \
    trap 'exit 143' TERM; \
    just ci-checks

[private]
ci-checks: lint typecheck _selection-check _ci-tests test-install test-remote-workspace docs sprawl sprawl-perf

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

[doc("Check and build the native readers.")]
native:
    cd native/ops-usage-filter && cargo fmt --check
    cd native/ops-usage-filter && cargo clippy --locked --all-targets --all-features -- -W clippy::pedantic -D warnings
    cd native/ops-usage-filter && cargo test --locked
    cd native/ops-usage-filter && cargo build --release --locked --target-dir target
    PYTHONPATH=plugin/scripts python3 -B tests/native_replay.py

[doc("Copy the native readers into an isolated home for replay.")]
stage-native home: native
    install -D -m 755 native/ops-usage-filter/target/release/ops-usage-filter "$1/.local/libexec/agent-ops/ops-usage-filter-v1"
    install -D -m 755 native/ops-usage-filter/target/release/ops-event-count "$1/.local/libexec/agent-ops/ops-event-count-v1"
    install -D -m 755 native/ops-usage-filter/target/release/ops-telemetry "$1/.local/libexec/agent-ops/ops-telemetry-v1"
