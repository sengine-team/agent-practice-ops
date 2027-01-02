#!/usr/bin/env bash
set -euo pipefail

script=$(realpath scripts/remote-workspace.bash)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
expect_unset=$(env -u AGENT_OPS_REMOTE_HOST "$script" status run/unit/a1 "$(printf '0%.0s' {1..40})" 2>&1 || true)
[[ $expect_unset == *"Set AGENT_OPS_REMOTE_HOST"* ]]
export AGENT_OPS_REMOTE_HOST=remote-host REMOTE_HOME="$scratch/remote"
mkdir -p "$scratch/bin" "$REMOTE_HOME"
export PATH="$scratch/bin:$PATH"
export GIT_AUTHOR_NAME=Pilot GIT_COMMITTER_NAME=Pilot
export GIT_AUTHOR_EMAIL=pilot@example.invalid GIT_COMMITTER_EMAIL=pilot@example.invalid

cat >"$scratch/bin/ssh" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
if [[ -n ${CHANGE_CHECKOUT:-} && ${!#} == *" '--remote' 'remote-host' 'report' "* ]]; then
	git -C "$CHANGE_CHECKOUT" commit --allow-empty -qm 'Changed during collection'
fi
if [[ ${DROP_REPORT:-} == yes && ${!#} == *" '--remote' 'remote-host' 'report' "* ]]; then
	printf 'Report connection dropped.\n' >&2
	exit 255
fi
if [[ ${DROP_REPLY:-} == yes ]]; then
	HOME=$REMOTE_HOME bash -c "${!#}"
	exit 255
fi
HOME=$REMOTE_HOME exec bash -c "${!#}"
SH
cat >"$scratch/bin/hostname" <<'SH'
#!/bin/sh
printf '%s\n' remote-host
SH
cat >"$scratch/bin/codex" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
while [[ $1 != --output-last-message ]]; do shift; done
case "${!#}" in
	commit)
		printf 'worker edit\n' > note
		git add note
		git commit -qm 'Worker edit'
		printf 'Updated note.\n' > "$2"
		;;
	dirty) printf 'save me\n' > untracked ;;
	fail) exit 42 ;;
	*) exit 3 ;;
esac
SH
chmod +x "$scratch/bin/"*
mkdir "$scratch/main"
cd "$scratch/main"
git init -q -b main
printf 'base\n' >note
git add note
git commit -qm Base
base=$(git rev-parse HEAD)
git commit -qm 'Later main commit' --allow-empty
main=$(git rev-parse HEAD)

attempt=run/unit/a1
workspace=$REMOTE_HOME/.local/state/agent-ops/remote-git/$attempt/checkout
ref=refs/heads/agent-ops/$attempt

expect_failure() {
	local expected=$1
	shift
	if "$@" >"$scratch/out" 2>"$scratch/err"; then
		printf 'Expected failure: %s\n' "$*" >&2
		exit 1
	fi
	if ! grep -hF -- "$expected" "$scratch/out" "$scratch/err"; then
		printf 'Expected diagnostic: %s\n' "$expected" >&2
		cat "$scratch/out" "$scratch/err" >&2
		exit 1
	fi
}

test_round_trip() {
	"$script" prepare "$attempt" "$base"
	[[ $(git -C "$workspace" rev-parse HEAD) == "$base" ]]
	[[ -z $(git -C "$workspace" remote) ]]
	expect_failure "different base" "$script" prepare "$attempt" "$main"
	expect_failure "complete" "$script" collect "$attempt" "$base"

	# The worker commits successfully, but the connection drops before main learns that.
	expect_failure "status" env DROP_REPLY=yes "$script" run "$attempt" "$base" <<<commit
	"$script" status "$attempt" "$base" | grep -F 'complete'
	"$script" run "$attempt" "$base" </dev/null
	expect_failure 'Report connection dropped.' env DROP_REPORT=yes "$script" collect "$attempt" "$base"
	if git show-ref --verify --quiet "$ref"; then
		exit 1
	fi
	"$script" collect "$attempt" "$base" | grep -Fx 'Updated note.'
	"$script" collect "$attempt" "$base" | grep -Fx 'Updated note.'
	[[ $(git rev-parse HEAD) == "$main" ]]
	[[ $(git rev-parse "$ref^") == "$base" ]]
	[[ $(git show "$ref:note") == 'worker edit' ]]
	[[ $(git rev-parse "$ref") == "$(git -C "$workspace" rev-parse HEAD)" ]]

	git update-ref "$ref" "$main"
	expect_failure "already points" "$script" collect "$attempt" "$base"
	[[ $(git rev-parse "$ref") == "$main" ]]

	git symbolic-ref "$ref" refs/heads/main
	expect_failure "already points" "$script" collect "$attempt" "$base"
	[[ $(git symbolic-ref "$ref") == refs/heads/main ]]
	[[ $(git rev-parse HEAD) == "$main" ]]
}

test_dirty_retry() {
	local dirty_attempt=run/unit/a2
	local dirty_workspace=${workspace%a1/checkout}a2/checkout
	"$script" prepare "$dirty_attempt" "$base"
	expect_failure "uncommitted" "$script" run "$dirty_attempt" "$base" <<<dirty
	"$script" prepare "$dirty_attempt" "$base"
	expect_failure "uncommitted" "$script" run "$dirty_attempt" "$base" <<<commit
	expect_failure "complete" "$script" collect "$dirty_attempt" "$base"
	[[ $(<"$dirty_workspace/untracked") == 'save me' ]]
	[[ $(git -C "$dirty_workspace" rev-parse HEAD) == "$base" ]]
}

test_clean_retry() {
	local retry_attempt=run/unit/a3
	"$script" prepare "$retry_attempt" "$base"
	expect_failure "status" "$script" run "$retry_attempt" "$base" <<<fail
	"$script" run "$retry_attempt" "$base" <<<commit
	"$script" collect "$retry_attempt" "$base" | grep -Fx 'Updated note.'
}

test_wrong_ancestry() {
	local stale_attempt=run/unit/a4
	local stale_workspace=${workspace%a1/checkout}a4/checkout
	local stale_ref=refs/heads/agent-ops/$stale_attempt
	"$script" prepare "$stale_attempt" "$base"
	printf 'Adopt this orphan.\n' >"${stale_workspace%/checkout}/report"
	git -C "$stale_workspace" commit-tree 'HEAD^{tree}' -m 'Unrelated root' >"${stale_workspace%/checkout}/completed"
	git -C "$stale_workspace" update-ref "$stale_ref" "$(<"${stale_workspace%/checkout}/completed")"
	expect_failure "does not descend" "$script" collect "$stale_attempt" "$base"
	[[ -z $(git show-ref "$stale_ref" || true) ]]
	[[ $(git rev-parse HEAD) == "$main" ]]
}

test_result_changed_during_collection() {
	local changed=run/unit/a5
	local checkout=${workspace%a1/checkout}a5/checkout
	local branch=refs/heads/agent-ops/$changed
	"$script" prepare "$changed" "$base"
	"$script" run "$changed" "$base" <<<commit
	expect_failure 'branch changed' env CHANGE_CHECKOUT="$checkout" "$script" collect "$changed" "$base"
	if git show-ref --verify --quiet "$branch"; then
		exit 1
	fi
	[[ $(git rev-parse HEAD) == "$main" ]]
}

test_lock_and_input() {
	local lock=$REMOTE_HOME/.local/state/agent-ops/remote-git/lock
	expect_failure "attempt" "$script" prepare '../unit/a4' "$base"
	[[ ! -e "$REMOTE_HOME/.local/state/agent-ops/unit" ]]
	expect_failure "object ID" "$script" prepare run/unit/a6 HEAD
	[[ ! -e "$REMOTE_HOME/.local/state/agent-ops/remote-git/run/unit/a6" ]]
	expect_failure 'busy' flock "$lock" "$script" status "$attempt" "$base"
	[[ $(git rev-parse HEAD) == "$main" ]]
}

test_round_trip
test_dirty_retry
test_clean_retry
test_wrong_ancestry
test_result_changed_during_collection
test_lock_and_input
