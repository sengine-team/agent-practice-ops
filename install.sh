#!/usr/bin/env bash
set -euo pipefail

usage() {
	printf '%s\n' 'Usage: ./install.sh {claude|codex|grok|agy|systemd}'
}

die() {
	printf 'agent-practice-ops: %s\n' "$*" >&2
	exit 1
}

managed_snapshot() {
	local suffix=${1#"$providers/"}
	[[ "$1" == "$providers/"* && "$suffix" =~ ^[0-9a-f]{40}$ ]]
}

refresh_systemd() {
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local refresh_lock installed snapshot directory link previous unit old target index
	local -a candidates=("$units"/*) links=() targets=()

	[[ -d $providers ]] || die 'Install Agent Ops for a host before refreshing systemd links.'
	exec {refresh_lock}<"$providers"
	flock "$refresh_lock"
	[[ -L $command_link && -x $command_link ]] ||
		die "Install Agent Ops for a host before refreshing systemd links. Check $command_link."
	installed=$(readlink -- "$command_link")
	snapshot=${installed%/plugin/scripts/agent-ops}
	if [[ $installed != "$snapshot/plugin/scripts/agent-ops" || -L $snapshot ]] ||
		! managed_snapshot "$snapshot"; then
		die "The command link at $command_link must point to an installed Agent Ops snapshot."
	fi
	[[ -d $snapshot/plugin/systemd ]] || die "No systemd units in $snapshot."

	for directory in "$units"/*.wants "$units"/*.requires "$units"/*.upholds; do
		[[ -d $directory && ! -L $directory ]] || continue
		candidates+=("$directory"/*)
	done
	for link in "${candidates[@]}"; do
		[[ -L $link ]] || continue
		previous=$(readlink -- "$link")
		if [[ $previous != /* ]]; then
			previous=$(realpath -ms -- "${link%/*}/$previous")
		fi
		unit=${previous##*/}
		old=${previous%/plugin/systemd/*}
		[[ $previous == "$old/plugin/systemd/$unit" ]] || continue
		managed_snapshot "$old" || continue
		target="$snapshot/plugin/systemd/$unit"
		[[ -f $target && ! -L $target ]] || die "Missing unit $target for $link."
		[[ $previous != "$target" ]] || continue
		links+=("$link")
		targets+=("$target")
	done

	for index in "${!links[@]}"; do
		ln -sfnT -- "${targets[index]}" "${links[index]}"
	done
	systemctl --user daemon-reload
	printf 'Refreshed %s Agent Ops systemd links for commit %s.\n' "${#links[@]}" "${snapshot##*/}"
}

codex_marketplace_source() {
	codex plugin marketplace list --json | python3 -I -c '
import json
import sys

for market in json.load(sys.stdin)["marketplaces"]:
    if market["name"] == "agent-practice-ops-local":
        source = market.get("marketplaceSource") or {}
        if source.get("sourceType") != "local":
            sys.exit("Agent Ops marketplace is not registered as local.")
        print(source["source"])
        break
'
}

verify_snapshot() {
	python3 -IB - "$stage/source" "$snapshot" <<'PY'
import sys
from pathlib import Path

source, snapshot = map(Path, sys.argv[1:])
sys.path.insert(0, str(source / "plugin/scripts"))
from agent_ops.codex_plugin_tree import SYMLINK, tree_digest

installed = tree_digest(snapshot)
if snapshot.is_symlink() or SYMLINK in installed.values() or installed != tree_digest(source):
    sys.exit(f"Snapshot at {snapshot} differs from the committed revision.")
PY
}

case "$#:${1-}" in
1:-h | 1:--help)
	usage
	exit 0
	;;
1:claude)
	command -v claude >/dev/null || die 'Install claude and make it available on PATH.'
	;;
1:codex)
	command -v codex >/dev/null || die 'Install codex and make it available on PATH.'
	command -v python3 >/dev/null || die 'Install Python 3 and make it available on PATH.'
	command -v flock >/dev/null || die 'Install flock and make it available on PATH.'
	;;
1:grok)
	command -v grok >/dev/null || die 'Install Grok and make it available on PATH.'
	command -v python3 >/dev/null || die 'Install Python 3 and make it available on PATH.'
	;;
1:agy)
	command -v agy >/dev/null || die 'Install Antigravity CLI (agy) and make it available on PATH.'
	command -v python3 >/dev/null || die 'Install Python 3 and make it available on PATH.'
	;;
1:systemd)
	command -v systemctl >/dev/null || die 'Install systemctl and make it available on PATH.'
	command -v flock >/dev/null || die 'Install flock and make it available on PATH.'
	;;
*)
	usage >&2
	exit 2
	;;
esac

providers=$(realpath -m -- "${XDG_DATA_HOME:-$HOME/.local/share}/agent-practices/host-providers/agent-practice-ops")
bin_dir="${AGENT_RUNS_BIN_DIR:-$HOME/.local/bin}"
command_link="$bin_dir/agent-ops"
if [[ $1 == systemd ]]; then
	refresh_systemd
	exit 0
fi

root=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)
revision=$(git -C "$root" rev-parse HEAD)
git -C "$root" cat-file -e "$revision:install.sh" ||
	die 'Commit the installer before installing.'

snapshot="$providers/$revision"
target="$snapshot/plugin/scripts/agent-ops"
mkdir -p -- "$providers" "$bin_dir"
if [[ $1 == codex ]]; then
	exec {install_lock}<"$providers"
	flock "$install_lock"
fi

if [[ -e "$command_link" || -L "$command_link" ]]; then
	[[ -L "$command_link" ]] ||
		die "Move the existing $command_link aside before installing this revision."
	previous=$(readlink -- "$command_link")
	if [[ $previous != "$target" ]]; then
		if [[ $1 != codex || $previous != */plugin/scripts/agent-ops ]] ||
			! managed_snapshot "${previous%/plugin/scripts/agent-ops}"; then
			die "Move the existing $command_link aside before installing this revision."
		fi
	fi
fi

if [[ $1 == codex || ! -d "$snapshot" ]]; then
	stage=$(mktemp -d "$providers/.staging.XXXXXXXX")
	trap 'rm -rf -- "$stage"' EXIT
	mkdir -m 755 -- "$stage/source"
	git -C "$root" archive "$revision" .claude-plugin .agents/plugins plugin | tar -x -C "$stage/source"
fi
if [[ ! -d "$snapshot" && ! -L "$snapshot" ]]; then
	if [[ $1 == codex ]]; then
		cp -a -- "$stage/source" "$stage/publish"
		mv -T -- "$stage/publish" "$snapshot"
	else
		mv -T -- "$stage/source" "$snapshot" || [[ -x "$target" ]] ||
			die "Could not publish $snapshot."
	fi
fi
[[ -x "$target" ]] || die "The snapshot is incomplete at $snapshot."
printf 'Installing Agent Ops from commit %s.\n' "$revision"

case "$1" in
claude) claude plugin install agent-ops --marketplace "$snapshot" ;;
codex)
	verify_snapshot
	registered=$(codex_marketplace_source)
	if [[ -n "$registered" && "$registered" != "$snapshot" ]]; then
		managed_snapshot "$registered" ||
			die "Agent Ops marketplace points outside the managed snapshots: $registered"
		codex plugin marketplace remove agent-practice-ops-local
	fi
	codex plugin marketplace add "$snapshot"
	codex plugin add agent-ops@agent-practice-ops-local
	python3 -IB "$stage/source/plugin/scripts/agent-ops" trust-codex-hooks ||
		die 'Codex hook verification failed. Correct the mismatch and rerun the installer.'
	;;
grok)
	grok plugin install "$snapshot/plugin" --trust
	"$snapshot/plugin/hooks/grok/install_grok_hooks.sh"
	;;
agy)
	agy plugin install "$snapshot/plugin"
	;;
esac
if [[ $1 == codex && ${previous-} != "$target" ]]; then
	ln -sfnT -- "$target" "$command_link"
elif [[ ! -L "$command_link" ]]; then
	ln -sT -- "$target" "$command_link"
fi
[[ $(readlink -- "$command_link") == "$target" ]] ||
	die "Could not link $command_link to $target."

if [[ $1 == codex && -n $registered && $registered != "$snapshot" ]]; then
	printf '%s\n' \
		'If an open Codex terminal reports changed plugin contents, exit and resume its saved session.' \
		'For a standing leader, save its handoff and run agent-ops oversee --rotate --handoff-pane PANE from a separate terminal.'
fi
