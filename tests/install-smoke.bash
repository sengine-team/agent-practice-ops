#!/usr/bin/env bash
set -euo pipefail

root=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/agent-runs install.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

export XDG_DATA_HOME="$scratch/data"
export GROK_HOME="$scratch/grok"
export AGENT_RUNS_BIN_DIR="$scratch/bin"
export AGENT_RUNS_INSTALL_LOG="$scratch/calls"
export PATH="$scratch/hosts:/usr/bin:/bin"
mkdir -p -- "$scratch/hosts" "$AGENT_RUNS_BIN_DIR"

cat >"$scratch/hosts/claude" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' claude "$@" >> "$AGENT_RUNS_INSTALL_LOG"
SH
cat >"$scratch/hosts/codex" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' codex "$@" >> "$AGENT_RUNS_INSTALL_LOG"
exit "${AGENT_RUNS_TEST_CODEX_STATUS:-0}"
SH
cat >"$scratch/hosts/grok" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' grok "$@" >> "$AGENT_RUNS_INSTALL_LOG"
SH
cat >"$scratch/hosts/agy" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' agy "$@" >> "$AGENT_RUNS_INSTALL_LOG"
SH
chmod +x "$scratch/hosts/"{claude,codex,grok,agy}

revision=$(git -C "$root" rev-parse HEAD)
snapshot="$XDG_DATA_HOME/agent-practices/host-providers/agent-practice-runs/$revision"
command_link="$AGENT_RUNS_BIN_DIR/agent-runs"
printf '%s\n' 'existing command' >"$command_link"
if "$root/install.sh" claude; then
	printf '%s\n' 'Installer overwrote an existing command.' >&2
	exit 1
fi
[[ $(cat "$command_link") == 'existing command' && ! -e "$AGENT_RUNS_INSTALL_LOG" ]]
rm -- "$command_link"

if AGENT_RUNS_TEST_CODEX_STATUS=9 "$root/install.sh" codex; then
	printf '%s\n' 'Installer ignored a failed marketplace registration.' >&2
	exit 1
else
	[[ $? -eq 9 ]]
fi
[[ ! -L "$command_link" ]]
: >"$AGENT_RUNS_INSTALL_LOG"
"$root/install.sh" claude
"$root/install.sh" codex
"$root/install.sh" grok
"$root/install.sh" grok
"$root/install.sh" agy
diff -u <(printf '%s\n' claude plugin install agent-runs --marketplace "$snapshot" \
	codex plugin marketplace add "$snapshot" codex plugin add agent-runs@agent-practice-runs-local \
	grok plugin install "$snapshot/plugin" --trust grok plugin install "$snapshot/plugin" --trust \
	agy plugin install "$snapshot/plugin") "$AGENT_RUNS_INSTALL_LOG"
jq -e --arg entry "'$snapshot/plugin'/hooks/common/hook.py" \
	'[.hooks[][] | .hooks[].command] | length == 6 and all(contains($entry))' \
	"$GROK_HOME/hooks/agent-runs-gate.json" >/dev/null
[[ $(readlink -- "$command_link") == "$snapshot/plugin/scripts/agent-runs" ]]
"$command_link" --help >/dev/null
