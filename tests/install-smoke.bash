#!/usr/bin/env bash
set -euo pipefail

root=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/agent-ops install.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

export XDG_DATA_HOME="$scratch/data"
export GROK_HOME="$scratch/grok"
export AGENT_RUNS_BIN_DIR="$scratch/bin"
export AGENT_RUNS_INSTALL_LOG="$scratch/calls"
export AGENT_RUNS_TEST_MARKETPLACE="$scratch/marketplace"
export PATH="$scratch/hosts:/usr/bin:/bin"
mkdir -p -- "$scratch/hosts" "$AGENT_RUNS_BIN_DIR"

for unit in "$root"/plugin/systemd/*.service; do
	if ! grep -Fxq 'Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin:%h/.local/share/mise/shims' "$unit"; then
		printf 'Expected mise shims after system directories in %s\n' "${unit##*/}" >&2
		exit 1
	fi
done

startup="$root/plugin/systemd/agent-oversee-startup.service"
export AOPS_PROBE="$scratch/probe"
mkdir -p "$AOPS_PROBE"
cat >"$scratch/hosts/herdr" <<'SH'
#!/bin/sh
if [ -f "$AOPS_PROBE/waited" ] && [ "${AOPS_NEVER_READY:-0}" = 0 ]; then
	printf '%s\n' '{"result":{"type":"workspace_list","workspaces":[]}}'
else
	printf '%s\n' '{"error":{"code":"server_not_running"}}'
fi
SH
cat >"$scratch/hosts/sleep" <<'SH'
#!/bin/sh
touch "$AOPS_PROBE/waited"
SH
cat >"$scratch/hosts/agent-ops" <<'SH'
#!/bin/sh
test "$1" = oversee && test -f "$AOPS_PROBE/waited" && touch "$AOPS_PROBE/started"
SH
chmod +x "$scratch/hosts/"{herdr,sleep,agent-ops}
startup_cmd=$(sed -n "s|^ExecStart=/bin/sh -c '\(.*\)'$|\1|p" "$startup")
startup_cmd=${startup_cmd//%h\/.local\/bin\/agent-ops/agent-ops}
/bin/sh -c "$startup_cmd"
[[ -f "$AOPS_PROBE/started" ]]
rm "$AOPS_PROBE/started"
if AOPS_NEVER_READY=1 /bin/sh -c "$startup_cmd"; then
	exit 1
fi
[[ ! -e "$AOPS_PROBE/started" ]]
for setting in After=graphical-session.target WantedBy=graphical-session.target Restart=on-failure RestartSec=10s StartLimitIntervalSec=5min StartLimitBurst=3; do
	grep -Fxq "$setting" "$startup"
done
rm "$scratch/hosts/"{herdr,sleep,agent-ops}

cat >"$scratch/hosts/claude" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' claude "$@" >> "$AGENT_RUNS_INSTALL_LOG"
SH
cat >"$scratch/hosts/codex" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' codex "$@" >> "$AGENT_RUNS_INSTALL_LOG"
[[ ${1-} == app-server ]] && exec python3 "$AGENT_RUNS_TEST_APP_SERVER"
case "$*" in
    'plugin marketplace list --json')
        if [[ -f "$AGENT_RUNS_TEST_MARKETPLACE" ]]; then
            jq -n --arg source "$(cat "$AGENT_RUNS_TEST_MARKETPLACE")" \
                '{marketplaces:[{name:"agent-practice-ops-local",marketplaceSource:{sourceType:"local",source:$source}}]}'
        else
            printf '%s\n' '{"marketplaces":[]}'
        fi
        ;;
    'plugin marketplace remove agent-practice-ops-local')
        rm -- "$AGENT_RUNS_TEST_MARKETPLACE"
        ;;
    'plugin marketplace add '*)
        if [[ ${AGENT_RUNS_TEST_CODEX_STATUS:-0} != 0 ]]; then
            exit "$AGENT_RUNS_TEST_CODEX_STATUS"
        fi
        printf '%s\n' "$4" > "$AGENT_RUNS_TEST_MARKETPLACE"
        ;;
esac
SH
# A Codex app-server that lists the snapshot's own hooks and records the trust written for them.
export AGENT_RUNS_TEST_APP_SERVER="$scratch/app-server.py"
export AGENT_RUNS_TEST_TRUSTED="$scratch/trusted.json"
cat >"$AGENT_RUNS_TEST_APP_SERVER" <<'PY'
import json, os, re, sys
root = os.environ["AGENT_RUNS_TEST_PLUGIN"]
store = os.environ["AGENT_RUNS_TEST_TRUSTED"]
spec = json.load(open(f"{root}/hooks/codex/hooks.json"))["hooks"]
def trusted():
    return json.load(open(store)) if os.path.exists(store) else {}
def hooks():
    seen = trusted()
    for event, groups in spec.items():
        snake = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
        for g, group in enumerate(groups):
            for h, hook in enumerate(group["hooks"]):
                key = f"agent-ops@agent-practice-ops-local:hooks/codex/hooks.json:{snake}:{g}:{h}"
                yield {"key": key, "pluginId": "agent-ops@agent-practice-ops-local",
                       "enabled": True,
                       "source": "plugin", "sourcePath": f"{root}/hooks/codex/hooks.json",
                       "command": hook["command"].replace("${CLAUDE_PLUGIN_ROOT}", root),
                       "currentHash": "sha256:d/sha256:c",
                       "trustStatus": "trusted" if key in seen else "modified"}
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    result = {}
    if msg["method"] == "hooks/list":
        result = {"data": [{"cwd": "/", "hooks": list(hooks()), "errors": [], "warnings": []}]}
    elif msg["method"] == "config/batchWrite":
        json.dump({**trusted(), **msg["params"]["edits"][0]["value"]}, open(store, "w"))
    print(json.dumps({"id": msg["id"], "result": result}), flush=True)
PY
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
snapshot="$XDG_DATA_HOME/agent-practices/host-providers/agent-practice-ops/$revision"
export AGENT_RUNS_TEST_PLUGIN="$snapshot/plugin"
command_link="$AGENT_RUNS_BIN_DIR/agent-ops"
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
# An old managed revision owns both the marketplace and the command link.
previous="${snapshot%/*}/0000000000000000000000000000000000000000"
printf '%s\n' "$previous" >"$AGENT_RUNS_TEST_MARKETPLACE"
ln -sfnT -- "$previous/plugin/scripts/agent-ops" "$command_link"
upgrade=$("$root/install.sh" codex)
grep -Fq 'agent-ops oversee --rotate --handoff-pane PANE' <<<"$upgrade"
reinstall=$("$root/install.sh" codex)
if grep -Fq 'agent-ops oversee --rotate --handoff-pane PANE' <<<"$reinstall"; then
	exit 1
fi
"$root/install.sh" grok
"$root/install.sh" grok
"$root/install.sh" agy
diff -u <(printf '%s\n' claude plugin install agent-ops --marketplace "$snapshot" \
	codex plugin marketplace list --json codex plugin marketplace remove agent-practice-ops-local \
	codex plugin marketplace add "$snapshot" codex plugin add agent-ops@agent-practice-ops-local \
	codex app-server \
	codex plugin marketplace list --json \
	codex plugin marketplace add "$snapshot" codex plugin add agent-ops@agent-practice-ops-local \
	codex app-server \
	grok plugin install "$snapshot/plugin" --trust grok plugin install "$snapshot/plugin" --trust \
	agy plugin install "$snapshot/plugin") "$AGENT_RUNS_INSTALL_LOG"
jq -e --arg entry "'$snapshot/plugin'/hooks/common/hook.py" \
	'[.hooks[][] | .hooks[].command] | length == 6 and all(contains($entry))' \
	"$GROK_HOME/hooks/agent-ops-gate.json" >/dev/null
[[ $(readlink -- "$command_link") == "$snapshot/plugin/scripts/agent-ops" ]]
"$command_link" --help >/dev/null
XDG_STATE_HOME="$scratch/brief-state" XDG_CONFIG_HOME="$scratch/brief-config" \
	python3 - "$command_link" <<'PY'
import os
import subprocess
import sys

command = sys.argv[1]
for size in (10, 100_000):
    subprocess.run(
        [command, "brief", "add", "--division", "smoke", "--title", "Piped brief",
         "--summary", "x" * size, "--severity", "info"],
        stdout=subprocess.DEVNULL, check=True,
    )
    for args in ([], ["--json"]):
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as output:
            result = subprocess.run(
                [command, "brief", "list", *args],
                stdout=output, stderr=subprocess.PIPE, check=False,
            )
        if result.returncode or result.stderr:
            sys.exit(f"brief list {args} with a closed pipe: {result.returncode}, {result.stderr!r}")
PY
jq -e 'length == 5 and all(.[]; .trusted_hash == "sha256:d" and .trusted_content_hash == "sha256:c")' \
	"$AGENT_RUNS_TEST_TRUSTED" >/dev/null
cp "$AGENT_RUNS_INSTALL_LOG" "$scratch/calls.before-mismatch"
printf '\n' >>"$snapshot/plugin/hooks/codex/hooks.json"
if "$root/install.sh" codex; then
	printf '%s\n' 'Installer accepted a modified snapshot.' >&2
	exit 1
fi
cmp "$AGENT_RUNS_INSTALL_LOG" "$scratch/calls.before-mismatch"

unset AGENT_OPS_DISPATCH_ID AGENT_OPS_MODE AGENT_RUNS_MODE AGENT_RUNS_UNIT AGENT_OPS_STATE_DIR
export XDG_CONFIG_HOME="$scratch/config"
export AOPS_SYSTEMCTL_CALLS="$scratch/systemctl.calls"
cat >"$scratch/hosts/systemctl" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ $# == 2 && $1 == --user && $2 == daemon-reload ]]
printf '%s\n' "$*" >>"$AOPS_SYSTEMCTL_CALLS"
exit "${AOPS_SYSTEMCTL_STATUS:-0}"
SH
chmod +x "$scratch/hosts/systemctl"
units="$XDG_CONFIG_HOME/systemd/user"
installed="${snapshot%/*}/1111111111111111111111111111111111111111"
mkdir -p "$units/"{timers.target.wants,agent-garden-refresh.service.d} "$installed/plugin/scripts"
cp -a "$snapshot/plugin/systemd" "$installed/plugin/"
cp "$snapshot/plugin/scripts/agent-ops" "$installed/plugin/scripts/"
ln -sfnT "$installed/plugin/scripts/agent-ops" "$command_link"
for unit in agent-garden-refresh.service agent-garden-refresh.timer agent-ops-tick.timer; do
	ln -s "$previous/plugin/systemd/$unit" "$units/$unit"
done
ln -s "$previous/plugin/systemd/agent-garden-refresh.timer" "$units/timers.target.wants/agent-garden-refresh.timer"
ln -s ../agent-garden-refresh.timer "$units/timers.target.wants/local-alias.timer"
ln -s /dev/null "$units/agent-garden.timer"
printf '%s\n' '[Service]' 'TimeoutStartSec=25min' >"$scratch/timeout.conf"
cp "$scratch/timeout.conf" "$units/agent-garden-refresh.service.d/"

mv "$installed/plugin/systemd/agent-ops-tick.timer" "$scratch/"
if "$root/install.sh" systemd; then
	printf '%s\n' 'Refresh accepted an installed snapshot missing a managed unit.' >&2
	exit 1
fi
[[ $(readlink "$units/agent-garden-refresh.service") == "$previous/plugin/systemd/agent-garden-refresh.service" ]]
[[ ! -e "$AOPS_SYSTEMCTL_CALLS" ]]
mv "$scratch/agent-ops-tick.timer" "$installed/plugin/systemd/"

if AOPS_SYSTEMCTL_STATUS=9 "$root/install.sh" systemd; then
	printf '%s\n' 'Refresh ignored a failed daemon-reload.' >&2
	exit 1
else
	[[ $? -eq 9 ]]
fi
"$root/install.sh" systemd
diff -u <(printf '%s\n' '--user daemon-reload' '--user daemon-reload') "$AOPS_SYSTEMCTL_CALLS"
for unit in agent-garden-refresh.service agent-garden-refresh.timer agent-ops-tick.timer timers.target.wants/agent-garden-refresh.timer; do
	[[ $(readlink "$units/$unit") == "$installed/plugin/systemd/${unit##*/}" ]]
done
[[ ! -L "$units/timers.target.wants/agent-ops-tick.timer" && ! -e "$units/agent-oversee-startup.service" ]]
[[ $(readlink "$units/timers.target.wants/local-alias.timer") == ../agent-garden-refresh.timer ]]
[[ $(readlink "$units/agent-garden.timer") == /dev/null ]]
cmp "$scratch/timeout.conf" "$units/agent-garden-refresh.service.d/timeout.conf"
[[ $(readlink "$command_link") == "$installed/plugin/scripts/agent-ops" ]]
cmp "$AGENT_RUNS_INSTALL_LOG" "$scratch/calls.before-mismatch"
ln -sfnT "$snapshot/plugin/scripts/agent-ops" "$command_link"

export XDG_STATE_HOME="$scratch/state"
export AGENT_OPS_TMP_ROOT="$scratch/pane-tmp"
export AOPS_HERDR_STATE="$scratch/herdr.json"
export AOPS_HERDR_CALLS="$scratch/herdr.calls"
state="$XDG_STATE_HOME/agent-ops"
mkdir -p "$XDG_CONFIG_HOME/agent-ops" "$state/prompts"
cat >"$XDG_CONFIG_HOME/agent-ops/config.toml" <<'TOML'
[divisions.smoke]
short = "sm"
kind = "claude"
TOML
printf '%s\n' '{"sm:ovr":{"pane_id":"w1:p1","started_at":1}}' >"$state/oversee-sessions.json"
printf '%s\n' 'Continue the smoke test handoff.' >"$state/prompts/handoff-ovr-sm.md"
printf '%s\n' '{"w1:p1":"ovr-sm"}' >"$AOPS_HERDR_STATE"

cat >"$scratch/hosts/herdr" <<'PY'
#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

state = Path(os.environ["AOPS_HERDR_STATE"])
agents = json.loads(state.read_text())
result = {}
with open(os.environ["AOPS_HERDR_CALLS"], "a") as log:
    print(json.dumps(sys.argv[1:]), file=log)
match sys.argv[1:]:
    case ["workspace", "list"]:
        label = os.environ.get("AOPS_HERDR_LABEL", "sm:ovr")
        result["workspaces"] = [{"workspace_id": "w1", "label": label, "agent_status": "idle"}]
    case ["agent", "list"]:
        result["agents"] = [
            {"workspace_id": "w1", "pane_id": pane, "name": name, "agent": "claude", "agent_status": "idle"}
            for pane, name in agents.items()
        ]
    case ["pane", "list"]:
        result["panes"] = [{"workspace_id": "w1", "pane_id": pane} for pane in agents]
    case ["tab", "list", *_]:
        result["tabs"] = []
    case ["tab", "create", *_]:
        result["root_pane"] = {"workspace_id": "w1", "pane_id": "w1:p2"}
    case ["agent", "start", name, *_]:
        if name in agents.values():
            print('{"error":{"code":"agent_name_taken"}}')
            sys.exit(1)
        agents["w1:p2"] = name
    case ["agent", "read", *_]:
        print("Claude Code\n> ")
        sys.exit(0)
    case ["agent", "rename", target, name]:
        pane = target if target in agents else next(p for p in agents if agents[p] == target)
        agents[pane] = "" if name == "--clear" else name
    case ["pane", "close", pane]:
        del agents[pane]
    case ["agent", "prompt", name, pointer]:
        assert name in agents.values()
        prompt = Path(pointer.removeprefix("Read ").removesuffix(" and follow it."))
        body = prompt.read_text()
        assert "Continue the smoke test handoff." in body
        if name == "oversee":
            assert "Pending handoffs: 1 (" in body
            assert "Verify the disposable queue" in body
            assert "w1:p1" in agents
    case ["agent", "wait", *_] | ["workspace", "rename", *_] | ["workspace" | "pane", "report-metadata", *_]:
        pass
    case _:
        sys.exit(f"Unexpected Herdr command: {sys.argv[1:]}")
state.write_text(json.dumps(agents))
print(json.dumps({"result": result}))
PY
chmod +x "$scratch/hosts/herdr"

rotation=(oversee sm --rotate --handoff-pane w1:p1 --cwd "$scratch")
rotated=$("$command_link" "${rotation[@]}")
[[ $rotated == 'rotated sm:ovr -> claude (w1:p2)' ]]
jq -e '. == {"w1:p2":"ovr-sm"}' "$AOPS_HERDR_STATE" >/dev/null
jq -e '."sm:ovr".pane_id == "w1:p2"' "$state/oversee-sessions.json" >/dev/null
[[ ! -e "$state/prompts/handoff-ovr-sm.md" ]]
archive=("$state/prompts/archive/handoff-ovr-sm-"*.md)
[[ ${#archive[@]} -eq 1 ]]
grep -Fxq 'Continue the smoke test handoff.' "${archive[0]}"
jq -se '[.[] | select(.[0:2] == ["agent","prompt"]) | .[2]] == ["ovr-sm"]' \
	"$AOPS_HERDR_CALLS" >/dev/null
# A repeated Stop from the old pane must leave Herdr untouched.
cp "$AOPS_HERDR_CALLS" "$scratch/herdr.after-rotation"
repeated=$("$command_link" "${rotation[@]}")
[[ -z $repeated ]]
cmp "$AOPS_HERDR_CALLS" "$scratch/herdr.after-rotation"

export AOPS_HERDR_LABEL=oversee
printf '%s\n' '{"oversee":{"pane_id":"w1:p0","started_at":1}}' >"$state/oversee-sessions.json"
printf '%s\n' '{"w1:p4":"oversee-sol-live","w1:p1":"oversee-sol-next","w1:p3":"other-agent"}' >"$AOPS_HERDR_STATE"
transcript="$scratch/rollout-outgoing.jsonl"
printf '%s\n' '{"type":"session_meta","payload":{"id":"disposable"}}' >"$transcript"
cp "$transcript" "$scratch/transcript.before"
rotation_cli="$root/plugin/scripts/agent-ops"
"$rotation_cli" handoff add sm 'Verify the disposable queue' 'Keep this item pending.' >/dev/null
"$rotation_cli" handoff list --json >"$scratch/queue.before"
general_rotation=(oversee --handoff-pane w1:p1 --kind claude --cwd "$scratch")
: >"$AOPS_HERDR_CALLS"
printf '%s\n' 'Continue the smoke test handoff.' >"$state/prompts/handoff-oversee.md"
[[ -z $("$rotation_cli" "${general_rotation[@]}") && ! -s $AOPS_HERDR_CALLS ]]
printf '%s\n' '{"oversee":{"pane_id":"w1:p1","started_at":1}}' >"$state/oversee-sessions.json"
rotated=$("$rotation_cli" "${general_rotation[@]}")
printf '%s\n' "$rotated"
[[ $rotated == 'rotated oversee -> claude (w1:p2)' ]]
jq -e '. == {"w1:p2":"oversee","w1:p3":"other-agent","w1:p4":"oversee-sol-live"}' "$AOPS_HERDR_STATE" >/dev/null
jq -se '[.[] | select(.[0:2] == ["pane","close"])] == [["pane","close","w1:p1"]]' \
	"$AOPS_HERDR_CALLS" >/dev/null
cmp "$transcript" "$scratch/transcript.before"
"$rotation_cli" handoff list --json >"$scratch/queue.after"
cmp "$scratch/queue.before" "$scratch/queue.after"
jq -e '.oversee.pane_id == "w1:p2"' "$state/oversee-sessions.json" >/dev/null
[[ ! -e "$state/prompts/handoff-oversee.md" ]]
grep -Fxq 'Continue the smoke test handoff.' "$state/prompts/archive/handoff-oversee-"*.md

refresh="$root/plugin/systemd/agent-garden-refresh.service"
refresh_timer="$root/plugin/systemd/agent-garden-refresh.timer"
grep -Fxq 'OnUnitActiveSec=30min' "$refresh_timer"
grep -Fxq 'ExecStart=%h/.local/bin/agent-ops garden --since 24h' "$refresh"
