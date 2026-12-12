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
    shfmt -d install.sh scripts/install.bash plugin/hooks/grok/install_grok_hooks.sh tests/install-smoke.bash scripts/legion-workspace.bash tests/legion-workspace.bash
    shellcheck install.sh scripts/install.bash plugin/hooks/grok/install_grok_hooks.sh tests/install-smoke.bash scripts/legion-workspace.bash tests/legion-workspace.bash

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

ci: lint typecheck test test-install test-legion-workspace docs agent-practice-sprawl
