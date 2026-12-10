#!/bin/sh
set -eu

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
	printf 'Usage: %s <dispatch-run-id>\n' "$0" >&2
	exit 2
fi

if ! summary=$(
	timeout -k 5s 90s ssh -T -o BatchMode=yes -o ConnectTimeout=5 \
		-o ForwardAgent=no omarchy-legion-laptop 'sh -s' <<'REMOTE'
set -eu

if [ "$(hostname -s)" != omarchy-legion-laptop ]; then
	printf 'SSH reached a host other than omarchy-legion-laptop.\n' >&2
	exit 1
fi

worker_dir=$(mktemp -d)
trap 'rm -rf -- "$worker_dir"' EXIT
cd "$worker_dir"

threads=$(getconf _NPROCESSORS_ONLN)
prompt="Turn this measurement into a one-sentence operator brief: $threads online CPU threads. Include the count and the words 'online CPU threads'. Return only the sentence."
timeout -k 5s 60s claude --print --model haiku --no-session-persistence \
	--setting-sources '' --settings '{"disableAllHooks":true}' \
	--strict-mcp-config --mcp-config '{"mcpServers":{}}' --tools '' -- "$prompt"
REMOTE
); then
	printf 'Legion worker failed. No brief was filed.\n' >&2
	exit 1
fi

case "$summary" in
*'
'* | '')
	printf 'Legion worker returned something other than a single sentence. No brief was filed.\n' >&2
	exit 1
	;;
esac

agent-ops brief add --division agent-practice --repo agent-practice-ops \
	--run "$1" --severity info --title 'Legion worker proof' \
	--summary "omarchy-legion-laptop via SSH (Claude Haiku): $summary"
