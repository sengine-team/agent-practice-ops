#!/usr/bin/env bash
set -euo pipefail

usage() {
	printf '%s\n' 'Usage: ./install.sh {claude|codex|grok|agy}'
}

die() {
	printf 'agent-practice-ops: %s\n' "$*" >&2
	exit 1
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
	;;
1:grok)
	command -v grok >/dev/null || die 'Install Grok and make it available on PATH.'
	command -v python3 >/dev/null || die 'Install Python 3 and make it available on PATH.'
	;;
1:agy)
	command -v agy >/dev/null || die 'Install Antigravity CLI (agy) and make it available on PATH.'
	command -v python3 >/dev/null || die 'Install Python 3 and make it available on PATH.'
	;;
*)
	usage >&2
	exit 2
	;;
esac

root=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)
revision=$(git -C "$root" rev-parse HEAD)
git -C "$root" cat-file -e "$revision:install.sh" ||
	die 'Commit the installer before installing.'

providers="${XDG_DATA_HOME:-$HOME/.local/share}/agent-practices/host-providers/agent-practice-ops"
snapshot="$providers/$revision"
bin_dir="${AGENT_RUNS_BIN_DIR:-$HOME/.local/bin}"
command_link="$bin_dir/agent-ops"
target="$snapshot/plugin/scripts/agent-ops"
if [[ -e "$command_link" || -L "$command_link" ]]; then
	[[ -L "$command_link" && $(readlink -- "$command_link") == "$target" ]] ||
		die "Move the existing $command_link aside before installing this revision."
fi

mkdir -p -- "$providers" "$bin_dir"
if [[ ! -d "$snapshot" ]]; then
	stage=$(mktemp -d "$providers/.staging.XXXXXXXX")
	trap 'rm -rf -- "$stage"' EXIT
	git -C "$root" archive "$revision" .claude-plugin .agents/plugins plugin | tar -x -C "$stage"
	chmod 755 "$stage"
	if ! mv -T -- "$stage" "$snapshot"; then
		[[ -x "$target" ]] || die "Could not publish $snapshot."
	fi
fi
[[ -x "$target" ]] || die "The snapshot is incomplete at $snapshot."
printf 'Installing Agent Ops from commit %s.\n' "$revision"

case "$1" in
claude) claude plugin install agent-ops --marketplace "$snapshot" ;;
codex)
	codex plugin marketplace add "$snapshot"
	codex plugin add agent-ops@agent-practice-ops-local
	;;
grok)
	grok plugin install "$snapshot/plugin" --trust
	"$snapshot/plugin/hooks/grok/install_grok_hooks.sh"
	;;
agy)
	agy plugin install "$snapshot/plugin"
	;;
esac
if [[ ! -L "$command_link" ]]; then
	ln -sT -- "$target" "$command_link"
fi
[[ $(readlink -- "$command_link") == "$target" ]] ||
	die "Could not link $command_link to $target."
if [[ $1 == codex ]]; then
	# Every update changes the plugin's content hash, so Codex marks the hooks modified.
	"$target" trust-codex-hooks ||
		die 'Installed, but its Codex hooks are not trusted. Fix the cause above, then run agent-ops trust-codex-hooks.'
fi
