#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
cp "$root/justfile" "$scratch/justfile"
cd "$scratch"
export XDG_RUNTIME_DIR="$scratch" PATH="$scratch:$PATH" TEST_AGREEMENT_LOG="$scratch/log"
export TEST_AGREEMENT_BASE=HEAD SPRAWL_BIN="$scratch/select"
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
git init -q -b master
git -c user.name=Fixture -c user.email=fixture@example.invalid -c commit.gpgsign=false commit -q --allow-empty -m fixture
cat >select <<'STUB'
#!/bin/sh
set -eu
case "$MODE" in
    error) exit 3 ;;
    fallback) exit 0 ;;
    *) echo './plugin/tests/test_example.py' ;;
esac
STUB
cat >uv <<'STUB'
#!/bin/sh
set -eu
if [ "$#" = 3 ]; then
    echo full >>calls
    [ "$MODE" != miss ]
else
    echo selected >>calls
    [ "$MODE" != extra ]
fi
STUB
chmod +x uv select
for MODE in pass miss extra fallback error; do
	export MODE
	: >calls
	rc=0
	just _ci-tests >output 2>&1 || rc=$?
	[[ $(grep -cx full calls) == 1 ]]
	case "$MODE" in
	pass) [[ $rc == 0 && $(tail -1 log) == *$'\tpass\tpass\tagree' ]] ;;
	miss) [[ $rc != 0 && $(tail -1 log) == *missed-failure ]] ;;
	extra) [[ $rc != 0 && $(tail -1 log) == *selected-only-failure ]] ;;
	fallback) [[ $rc == 0 && $(tail -1 log) == *full-fallback && $(cat calls) == full ]] ;;
	error) [[ $rc != 0 && $(tail -1 log) == *selector-error && $(cat calls) == full ]] ;;
	esac
done
