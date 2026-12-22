#!/usr/bin/env bash
set -euo pipefail
umask 077

die() {
	printf '%s\n' "$*" >&2
	exit 1
}

prepare_remote() {
	if [[ -d $workspace ]]; then
		check_base
		return
	fi
	mkdir -p -- "${workspace%/*}"
	scratch=$(mktemp -d "$state/prepare.XXXXXX")
	trap 'rm -rf -- "$scratch"' EXIT
	cat >"$scratch/base.bundle"
	git init -q --template= --object-format=sha1 "$scratch/checkout"
	git -C "$scratch/checkout" fetch -q --no-tags "$scratch/base.bundle" refs/heads/base
	[[ $(git -C "$scratch/checkout" rev-parse FETCH_HEAD) == "$base" ]] ||
		die 'Bundle does not contain the assigned base.'
	git -C "$scratch/checkout" switch -q -c "${ref#refs/heads/}" "$base"
	rm -- "$scratch/base.bundle"
	printf '%s\n' "$base" >"$scratch/base"
	mv -T -- "$scratch" "$workspace"
	trap - EXIT
}

check_base() {
	[[ -f $workspace/base ]] || die "Attempt is missing on the remote host. Run prepare for $attempt."
	[[ $(<"$workspace/base") == "$base" ]] || die "Attempt $attempt already has a different base."
}

check_checkout() {
	[[ $(git symbolic-ref -q HEAD) == "$ref" ]] || die "Attempt checkout lost its assigned branch."
	local changes
	changes=$(git status --porcelain=v1 --untracked-files=all --ignored=matching)
	[[ -z $changes ]] || die "Attempt has uncommitted work. Inspect it with status. The remote host kept the checkout."
}

check_completed() {
	[[ -s $workspace/completed ]] || die "Attempt has no completed result. Inspect it with status."
	check_checkout
	[[ $(git rev-parse HEAD) == "$(<"$workspace/completed")" ]] ||
		die "Attempt branch changed after completion."
}

run_worker() {
	check_checkout
	if [[ -s $workspace/completed ]]; then
		check_completed
		printf 'Attempt already complete. Run collect.\n' >&2
		return
	fi
	[[ $(git rev-parse HEAD) == "$base" ]] ||
		die "Attempt has a commit without a completion record. Inspect it with status. The remote host kept the checkout."
	[[ -n $1 ]] || die 'Pass a job prompt on stdin.'
	local prompt=$1 commit
	rm -f -- "$workspace/report.pending"
	if ! timeout -k 10s 180s codex exec --ignore-user-config --ephemeral \
		--sandbox workspace-write --add-dir "$PWD/.git" --model gpt-6.2-sol \
		--output-last-message "$workspace/report.pending" \
		-- "$prompt" </dev/null >"$workspace/worker.log" 2>&1; then
		die "Worker failed. Inspect it with status. The remote host kept $workspace/worker.log and the checkout."
	fi
	check_checkout
	commit=$(git rev-parse HEAD)
	if [[ $commit == "$base" ]] || ! git merge-base --is-ancestor "$base" "$commit"; then
		die 'Worker must commit a descendant of the assigned base.'
	fi
	[[ -s $workspace/report.pending ]] || die 'Worker did not write a report. The remote host kept the checkout.'
	mv -- "$workspace/report.pending" "$workspace/report"
	printf '%s\n' "$commit" >"$workspace/completed.pending"
	mv -- "$workspace/completed.pending" "$workspace/completed"
}

remote() {
	[[ $(hostname -s) == "$expected_host" ]] || die "SSH reached a host other than $expected_host."
	state=$HOME/.local/state/agent-ops/remote-git
	workspace=$state/$attempt
	mkdir -p -- "$state"
	exec 9>"$state/lock"
	flock -n 9 || die 'Remote workspace is busy. Retry status after the active command exits.'

	if [[ $action == prepare ]]; then
		prepare_remote
		return
	fi
	check_base
	cd -- "$workspace/checkout"
	case $action in
	run) run_worker "$1" ;;
	status)
		printf '%s\n' "$workspace/checkout"
		git status --short --branch --untracked-files=all --ignored=matching
		git log -1 --format='%H %s'
		if [[ -s $workspace/completed ]]; then
			printf 'complete %s\n' "$(<"$workspace/completed")"
		else
			printf 'incomplete\n'
		fi
		;;
	collect)
		check_completed
		git bundle create - "$ref" "^$base"
		;;
	report)
		check_completed
		[[ $(<"$workspace/completed") == "$1" ]] || die 'Report belongs to a different commit.'
		cat -- "$workspace/report"
		;;
	esac
}

quote_remote() {
	local word
	for word in "$@"; do
		printf " '%s'" "${word//\'/\'\\\'\'}"
	done
}

on_remote() {
	local command
	command=$(quote_remote "$(cat -- "${BASH_SOURCE[0]}")" remote-workspace --remote "$AGENT_OPS_REMOTE_HOST" "$@")
	ssh -T -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 \
		-o ServerAliveCountMax=2 -o ForwardAgent=no "$AGENT_OPS_REMOTE_HOST" "bash -c$command"
}

prepare() {
	local repo
	repo=$(git rev-parse --show-toplevel)
	git init -q --bare --template= --object-format=sha1 "$scratch/seed.git"
	git -C "$scratch/seed.git" fetch -q --no-tags "$repo" "$base:refs/heads/base"
	git -C "$scratch/seed.git" bundle create "$scratch/base.bundle" refs/heads/base
	on_remote prepare "$attempt" "$base" <"$scratch/base.bundle"
}

collect() {
	local advertised commit
	on_remote collect "$attempt" "$base" </dev/null >"$scratch/result.bundle"
	advertised=$(git bundle list-heads "$scratch/result.bundle")
	commit=${advertised%% *}
	[[ $commit =~ ^[0-9a-f]{40}$ && $advertised == "$commit $ref" && $commit != "$base" ]] ||
		die 'Bundle did not advertise a new commit on the assigned branch.'
	git bundle unbundle "$scratch/result.bundle" "$ref" >/dev/null
	git merge-base --is-ancestor "$base" "$commit" || die 'Returned commit does not descend from the assigned base.'
	on_remote report "$attempt" "$base" "$commit" </dev/null >"$scratch/report"
	[[ -s $scratch/report ]] || die 'The remote host returned an empty report.'

	if ! git update-ref --no-deref "$ref" "$commit" '' 2>"$scratch/ref-error"; then
		if git symbolic-ref -q "$ref" >/dev/null || [[ $(git rev-parse --verify "$ref") != "$commit" ]]; then
			cat "$scratch/ref-error" >&2
			die "$ref already points elsewhere or could not be created. Review the local ref."
		fi
	fi
	printf '%s %s\n' "$ref" "$commit" >&2
	cat -- "$scratch/report"
}

main() {
	case $action in
	prepare | collect)
		scratch=$(mktemp -d)
		trap 'rm -rf -- "$scratch"' EXIT
		"$action"
		;;
	run)
		local prompt
		prompt=$(cat)
		on_remote run "$attempt" "$base" "$prompt" </dev/null ||
			die "Run failed or disconnected. Check status for $attempt before retrying."
		;;
	status) on_remote status "$attempt" "$base" </dev/null ;;
	*) die 'Unknown action. Use prepare, run, status or collect.' ;;
	esac
}

entry=main
if [[ ${1:-} == --remote ]]; then
	entry=remote
	expected_host=${2:-}
	shift 2
fi
[[ $# -ge 3 ]] || die 'Usage: remote-workspace.bash <prepare|run|status|collect> <run/unit/attempt> <base-object-id>'
action=$1 attempt=$2 base=$3
shift 3
[[ $attempt =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]*/[a-zA-Z0-9][a-zA-Z0-9_-]*/[a-zA-Z0-9][a-zA-Z0-9_-]*$ ]] ||
	die 'Use a run/unit/attempt identifier with letters, numbers, hyphens or underscores.'
[[ $base =~ ^[0-9a-f]{40}$ ]] || die 'Base must be a full SHA-1 commit object ID.'
ref=refs/heads/agent-ops/$attempt
if [[ $entry == main ]]; then
	[[ -n ${AGENT_OPS_REMOTE_HOST:-} ]] || die 'Set AGENT_OPS_REMOTE_HOST to the SSH host that runs the attempt.'
	[[ $# == 0 ]] || die 'Run takes its prompt on stdin.'
	[[ $(git rev-parse --verify "$base^{commit}") == "$base" ]] || die 'Base must be a local commit.'
fi
"$entry" "$@"
