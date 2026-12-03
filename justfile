set shell := ["sh", "-eu", "-c"]
set positional-arguments

default:
    @just --list --unsorted

install host:
    ./install.sh "$1"

# agent-practice-builds: pytest
[doc("Run the Agent Runs pytest suite or pass pytest selectors.")]
test *args:
    uv run --locked pytest "$@"

lint:
    uv run --locked ruff check plugin/scripts plugin/hooks plugin/tests
    uv run --locked ruff format --check plugin/scripts plugin/hooks plugin/tests
    shfmt -d install.sh plugin/hooks/grok/install_grok_hooks.sh tests/install-smoke.bash
    shellcheck install.sh plugin/hooks/grok/install_grok_hooks.sh tests/install-smoke.bash

typecheck:
    cd plugin && uv run --project .. --locked basedpyright scripts hooks

docs:
    agent-practice-docs check --strict

agent-practice-sprawl *args:
    agent-practice-sprawl check --strict --no-update "$@"

test-install:
    bash tests/install-smoke.bash

ci: lint typecheck test test-install docs agent-practice-sprawl
