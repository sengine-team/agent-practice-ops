#!/usr/bin/env bash
set -euo pipefail

just_bin=$(command -v just)
root=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/agent-ops install.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

export HOME="$scratch/home"
export XDG_DATA_HOME="$scratch/data"
export XDG_CONFIG_HOME="$scratch/config"
export XDG_STATE_HOME="$scratch/state"
export GROK_HOME="$scratch/grok"
export CLAUDE_CONFIG_DIR="$HOME/.claude"
export CODEX_HOME="$scratch/codex"
export AGENT_RUNS_BIN_DIR="$scratch/bin"
export AGENT_RUNS_INSTALL_LOG="$scratch/calls"
export AOPS_SKIP_INSTALL_GATES=1
export PATH="$scratch/hosts:/usr/bin:/bin"
mkdir -p -- "$scratch/hosts" "$AGENT_RUNS_BIN_DIR"
# Never reach the real user manager. A later stub records the expected calls.
printf '%s\n' '#!/bin/sh' 'exit 1' >"$scratch/hosts/systemctl"
chmod +x "$scratch/hosts/systemctl"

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

cat >"$scratch/hosts/herdr" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' herdr "$@" >> "$AGENT_RUNS_INSTALL_LOG"
if [[ -n ${AOPS_HERDR_INTEGRATION_LOG:-} ]]; then
	printf '%s\n' "$*" >> "$AOPS_HERDR_INTEGRATION_LOG"
fi
SH
chmod +x "$scratch/hosts/herdr"

cat >"$scratch/hosts/claude" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' claude "$@" >> "$AGENT_RUNS_INSTALL_LOG"
market="$HOME/market.json"
plugin="$HOME/plugin.json"
mkdir -p "$HOME"
case "$2 ${3-}" in
	'marketplace list') if [[ -f $market ]]; then cat "$market"; else echo '[]'; fi ;;
	'marketplace add') [[ ! -e $market ]]; jq -n --arg p "$4" '[{name:"agent-practice-ops-local",path:$p}]' >"$market" ;;
	'marketplace remove') rm -f "$market" "$plugin" ;;
	'marketplace update') [[ -f $market ]] ;;
	'list --json') if [[ -f $plugin ]]; then cat "$plugin"; else echo '[]'; fi ;;
	'install '*|'update '*) jq -n --arg id "$3" '[{id:$id,scope:"user",enabled:true}]' >"$plugin" ;;
	'uninstall '*) rm "$plugin" ;;
	*) exit 2 ;;
esac
SH
cat >"$scratch/hosts/codex" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' codex "$@" >> "$AGENT_RUNS_INSTALL_LOG"
if [[ ${1-} == app-server ]]; then
    shift
    exec python3 "$AGENT_RUNS_TEST_APP_SERVER" "$@"
fi
case "$*" in
    'plugin marketplace list --json')
        python3 -c '
import json, os, tomllib
from pathlib import Path
config = Path(os.environ["CODEX_HOME"]) / "config.toml"
markets = tomllib.loads(config.read_text())["marketplaces"] if config.exists() else {}
print(json.dumps({"marketplaces": [{"name": name} for name in markets]}))
'
        ;;
    'plugin marketplace add '*)
        if [[ ${AGENT_RUNS_TEST_CODEX_STATUS:-0} != 0 ]]; then
            exit "$AGENT_RUNS_TEST_CODEX_STATUS"
        fi
        echo codex-marketplace-add >> "$AGENT_RUNS_INSTALL_LOG"
        market=${4##*/}
        printf '\n[marketplaces.%s]\nsource_type = "local"\nsource = "%s"\n' \
            "$market" "$4" >> "$CODEX_HOME/config.toml"
        ;;
    *) exit 7 ;;
esac
SH
# A Codex app-server that lists the snapshot's own hooks and records the trust written for them.
export AGENT_RUNS_TEST_APP_SERVER="$scratch/app-server.py"
export AGENT_RUNS_TEST_TRUSTED="$scratch/trusted.json"
cat >"$AGENT_RUNS_TEST_APP_SERVER" <<'PY'
import json, os, re, sys
from pathlib import Path

store = Path(os.environ["AGENT_RUNS_TEST_TRUSTED"])
home = Path(os.environ["CODEX_HOME"])
def state():
    return json.loads(store.read_bytes()) if store.exists() else {"plugins": {}, "trust": {}}
def plugins():
    configured = state()["plugins"]
    if sys.argv[1:]:
        assert sys.argv[1] == "-c"
        configured[sys.argv[2].split(".")[1]] = {"enabled": True}
    return configured
def hooks():
    trusted = state()["trust"]
    source = home / "hooks.json"
    if source.is_file():
        command = json.loads(source.read_bytes())["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        key = f"{source}:session_start:0:0"
        current = f"sha256:{command}"
        saved = trusted.get(key, {}).get("trusted_hash")
        yield {"key": key, "enabled": True, "source": "user", "sourcePath": str(source),
               "command": command, "currentHash": current,
               "trustStatus": "trusted" if saved == current else "modified"}
    for plugin, config in plugins().items():
        if not config["enabled"]:
            continue
        _, market = plugin.split("@")
        (root,) = (home / "plugins/cache" / market / "agent-ops").iterdir()
        source = root / "hooks/codex/hooks.json"
        if not source.is_file():
            continue
        for event, groups in json.loads(source.read_bytes())["hooks"].items():
            snake = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
            for g, group in enumerate(groups):
                for h, hook in enumerate(group["hooks"]):
                    key = f"{plugin}:hooks/codex/hooks.json:{snake}:{g}:{h}"
                    yield {"key": key, "pluginId": plugin, "enabled": True,
                           "source": "plugin", "sourcePath": str(source),
                           "command": hook["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(root)),
                           "currentHash": "sha256:d/sha256:c",
                           "trustStatus": "trusted" if key in trusted else "modified"}
def write(edits):
    current = state()
    for edit in edits:
        path, value = edit["keyPath"], edit["value"]
        if path == "hooks.state":
            current["trust"].update(value)
        else:
            current["plugins"][path.split(".")[1]] = {"enabled": value}
    store.write_text(json.dumps(current))
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    result = {}
    if msg["method"] == "hooks/list":
        result = {"data": [{"cwd": "/", "hooks": list(hooks())}]}
    elif msg["method"] == "config/read":
        result = {"config": {"plugins": plugins()}}
    elif msg["method"] == "config/batchWrite":
        write(msg["params"]["edits"])
    print(json.dumps({"id": msg["id"], "result": result}), flush=True)
PY
cat >"$scratch/hosts/grok" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' grok "$@" >> "$AGENT_RUNS_INSTALL_LOG"
db="$GROK_HOME/plugins.json"
case $2 in
	list) cat "$db" ;;
	uninstall) [[ $3 == agent-ops ]]; jq 'del(.[first(keys[] as $i | select(.[$i].name=="agent-ops") | $i)])' "$db" >"$db.tmp"; mv "$db.tmp" "$db" ;;
	install) jq -e 'all(.[]; .name!="agent-ops")' "$db" >/dev/null
		jq --arg source "$3" '. + [{name:"agent-ops",repo_key:"current",source:$source}]' "$db" >"$db.tmp"; mv "$db.tmp" "$db" ;;
	*) exit 2 ;;
esac
SH
cat >"$scratch/hosts/agy" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' agy "$@" >> "$AGENT_RUNS_INSTALL_LOG"
installed="$HOME/agy-agent-ops"
case $2 in
	list) [[ -z ${AGENT_RUNS_TEST_AGY_LIST_FAILS:-} ]] || exit 1
	if [[ -d $installed ]]; then
		jq -n --arg path "$installed" '[{name:"agent-ops",source:"antigravity",path:$path}]'
	else
		printf '[]\n'
	fi ;;
	validate) [[ $4 == --strict && -f $3/hooks.json && ! -e $3/hooks/hooks.json ]] ;;
	install) [[ -f $3/hooks/common/hook.py ]]; rm -rf -- "$installed"; cp -a -- "$3" "$installed" ;;
	*) exit 2 ;;
esac
SH
chmod +x "$scratch/hosts/"{claude,codex,grok,agy}

revision=$(git -C "$root" rev-parse HEAD)
snapshot="$XDG_DATA_HOME/agent-practices/host-providers/agent-practice-ops/$revision"
command_link="$AGENT_RUNS_BIN_DIR/agent-ops"
mkdir -p "$GROK_HOME"
printf '%s\n' '[{"name":"agent-ops","repo_key":"one"},{"name":"agent-ops","repo_key":"two"},{"name":"keep","repo_key":"other"}]' >"$GROK_HOME/plugins.json"
sh "$root/install.sh" --host all --dry-run
[[ ! -e $XDG_DATA_HOME && ! -e $AGENT_RUNS_INSTALL_LOG ]]
if "$root/install.sh" --host codex,invalid; then exit 1; else [[ $? == 2 ]]; fi
mv "$scratch/hosts/agy" "$scratch/agy"
for tool in bash git realpath dirname; do ln -s "$(command -v "$tool")" "$scratch/hosts/$tool"; done
if PATH="$scratch/hosts" "$root/install.sh" --host all; then exit 1; else [[ $? == 1 ]]; fi
[[ ! -e $XDG_DATA_HOME && ! -e $AGENT_RUNS_INSTALL_LOG ]]
PATH="$scratch/hosts" "$root/install.sh" --host auto --dry-run >"$scratch/auto"
grep -Fq 'Skipping missing agy' "$scratch/auto"
mv "$scratch/agy" "$scratch/hosts/agy"
"$root/install.sh" --host none --revision "$revision"
[[ -L $command_link ]]
calls=$(cat -- "$AGENT_RUNS_INSTALL_LOG")
[[ $calls == $'claude\nplugin\nmarketplace\nlist\n--json\ngrok\nplugin\nlist\n--json\nagy\nplugin\nlist\n--json' ]]
rm -- "$AGENT_RUNS_INSTALL_LOG"
"$root/install.sh" --cli-only --uninstall
[[ ! -L $command_link ]]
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
	[[ $? -eq 1 ]]
fi
[[ ! -L "$command_link" ]]
: >"$AGENT_RUNS_INSTALL_LOG"
"$root/install.sh" claude
previous="${snapshot%/*}/0000000000000000000000000000000000000000"
matching=$("$root/install.sh" --cli-only 2>&1)
[[ $matching != *'Claude marketplace still uses'* ]]
jq --arg p "$previous" '.[0].path=$p' "$HOME/market.json" >"$scratch/old-market"
mv -- "$scratch/old-market" "$HOME/market.json"
split=$("$root/install.sh" --cli-only 2>&1)
grep -Fq "Agent Ops CLI uses $revision, but the Claude marketplace still uses $previous." <<<"$split"
jq -e --arg p "$previous" '.[0].path==$p' "$HOME/market.json" >/dev/null
installed_cli=$(readlink -- "$command_link")
[[ $installed_cli == "$snapshot/plugin/scripts/agent-ops" ]]
ln -sfnT -- "$previous/plugin/scripts/agent-ops" "$command_link"
printf '%s\n' '{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"initial"}]}]}}' >"$CODEX_HOME/hooks.json"
upgrade=$("$root/install.sh" codex)
grep -Fq 'Activated Codex hook bundle ' <<<"$upgrade"
grep -Fq "Trusted Codex hook $CODEX_HOME/hooks.json:session_start:0:0." <<<"$upgrade"
cache=("$CODEX_HOME"/plugins/cache/agent-practice-ops-local-[0-9a-f]*/agent-ops/*)
[[ ${#cache[@]} == 1 && -f "${cache[0]}/hooks/common/hook.py" ]]
[[ ! -e "${cache[0]}/tests" && ! -e "${cache[0]}/skills" && ! -e "${cache[0]}/systemd" ]]
inode=$(stat -c '%i' "${cache[0]}/hooks/codex/hooks.json")
printf '%s\n' '{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"updated"}]}]}}' >"$CODEX_HOME/hooks.json"
reinstall=$("$root/install.sh" codex)
grep -Fq 'is already installed and trusted' <<<"$reinstall"
jq -e --arg key "$CODEX_HOME/hooks.json:session_start:0:0" '.trust[$key].trusted_hash == "sha256:updated"' "$AGENT_RUNS_TEST_TRUSTED" >/dev/null
[[ $(stat -c '%i' "${cache[0]}/hooks/codex/hooks.json") == "$inode" ]]
[[ $(grep -Fxc 'codex-marketplace-add' "$AGENT_RUNS_INSTALL_LOG") == 2 ]]
companion=("$CODEX_HOME"/plugins/cache/agent-practice-ops-local-skills-*/agent-ops/*)
[[ -f "${companion[0]}/skills/agent-ops/SKILL.md" && ! -e "${companion[0]}/hooks" ]]
cmp "$snapshot/plugin/skills/oversee/SKILL.md" "${companion[0]}/skills/oversee/SKILL.md"
# A former checkout can have registered the same marketplace name at another path.
git clone -q --shared "$root" "$scratch/moved-checkout"
jq '.[0].path="old-checkout"' "$HOME/market.json" >"$scratch/old-market"
mv "$scratch/old-market" "$HOME/market.json"
"$scratch/moved-checkout/install.sh" --host all
jq -e --arg p "$snapshot" '.[0].path==$p' "$HOME/market.json" >/dev/null
"$root/install.sh" --host grok,claude --host agy
"$root/install.sh" grok
jq -e 'map(.name)|sort==["agent-ops","keep"]' "$GROK_HOME/plugins.json" >/dev/null
matching=$("$root/install.sh" --cli-only 2>&1)
[[ $matching != *'Grok plugin still uses'* ]]
[[ $matching != *'Warning:'*Antigravity* ]]
printf '\nold copy\n' >>"$HOME/agy-agent-ops/hooks.json"
split_agy=$("$root/install.sh" --cli-only 2>&1)
grep -Fq "Agent Ops CLI uses $revision, but the Antigravity plugin at $HOME/agy-agent-ops differs." <<<"$split_agy"
[[ $(tail -n 1 "$HOME/agy-agent-ops/hooks.json") == 'old copy' ]]
"$root/install.sh" agy
cmp "$snapshot/plugin/hooks.json" "$HOME/agy-agent-ops/hooks.json"
unlisted=$(AGENT_RUNS_TEST_AGY_LIST_FAILS=1 "$root/install.sh" --cli-only 2>&1)
grep -Fq 'Warning: could not check the installed Agent Ops Antigravity plugin.' <<<"$unlisted"
mv -- "$HOME/agy-agent-ops" "$scratch/agy-plugin"
absent=$("$root/install.sh" --cli-only 2>&1)
[[ $absent != *'Warning:'*Antigravity* ]]
mv -- "$scratch/agy-plugin" "$HOME/agy-agent-ops"
jq --arg source "$previous/plugin" 'map(if .name=="agent-ops" then .source=$source else . end)' \
	"$GROK_HOME/plugins.json" >"$scratch/old-grok"
mv -- "$scratch/old-grok" "$GROK_HOME/plugins.json"
split=$("$root/install.sh" --cli-only 2>&1)
grep -Fq "Agent Ops CLI uses $revision, but the Grok plugin still uses $previous/plugin." <<<"$split"
jq -e --arg source "$previous/plugin" 'any(.[]; .name=="agent-ops" and .source==$source)' \
	"$GROK_HOME/plugins.json" >/dev/null
installed_cli=$(readlink -- "$command_link")
[[ $installed_cli == "$snapshot/plugin/scripts/agent-ops" ]]
"$root/install.sh" --host grok,claude --uninstall --skip-cli
jq -e 'map(.name)==["keep"]' "$GROK_HOME/plugins.json" >/dev/null
[[ ! -f $HOME/market.json && ! -f $GROK_HOME/hooks/agent-ops-gate.json && -L $command_link ]]
"$root/install.sh" grok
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
jq -e --arg user "$CODEX_HOME/hooks.json:session_start:0:0" \
	'.trust | del(.[$user]) | length == 5 and all(.[]; .trusted_hash == "sha256:d" and .trusted_content_hash == "sha256:c")' \
	"$AGENT_RUNS_TEST_TRUSTED" >/dev/null
cp "$AGENT_RUNS_INSTALL_LOG" "$scratch/calls.before-mismatch"
printf '\n' >>"$snapshot/plugin/hooks/codex/hooks.json"
if "$root/install.sh" codex; then
	printf '%s\n' 'Installer accepted a modified snapshot.' >&2
	exit 1
fi
cmp "$AGENT_RUNS_INSTALL_LOG" "$scratch/calls.before-mismatch"

unset AGENT_OPS_DISPATCH_ID AGENT_OPS_MODE AGENT_RUNS_MODE AGENT_RUNS_UNIT AGENT_OPS_STATE_DIR
unset HERDR_ENV HERDR_WORKSPACE_ID CLAUDE_CODE_SESSION_ID CODEX_THREAD_ID AGENT_RUNS_RUN_ID
export AOPS_SYSTEMCTL_CALLS="$scratch/systemctl.calls"
cat >"$scratch/hosts/systemctl" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
if [[ "$*" == '--user show agent-ops-dashboard.service -p FragmentPath --value' ]]; then
	printf '%s\n' "$XDG_CONFIG_HOME/systemd/user/agent-ops-dashboard.service"
	exit
fi
if [[ "$*" == '--user is-active --quiet agent-ops-dashboard.service' ]]; then
	[[ -n ${AOPS_DASHBOARD_ACTIVE:-} ]]
	exit
fi
case $2 in
show)
	unit="$XDG_CONFIG_HOME/systemd/user/$3"
	case $5 in
	FragmentPath) if [[ -f $unit ]]; then printf '%s\n' "$unit"; fi ;;
	ActiveState)
		if [[ $3 == agent-ops-cleanup.timer && -n ${AOPS_DAILY_ACTIVE:-} &&
			! -e $XDG_CONFIG_HOME/daily-stopped ]]; then
			echo active
		elif [[ $3 == agent-ops-cleanup.service ]] &&
			[[ -n ${AOPS_DAILY_BUSY:-} || ( -n ${AOPS_DAILY_RACE:-} && -e $XDG_CONFIG_HOME/daily-stopped ) ]]; then
			echo activating
		else
			echo inactive
		fi
		;;
	LoadState) if [[ -L $unit && $(readlink "$unit") == /dev/null ]]; then echo masked; fi ;;
	UnitFileState) echo enabled ;;
	esac
	exit
	;;
esac
case "$*" in
'--user stop agent-ops-cleanup.timer') touch "$XDG_CONFIG_HOME/daily-stopped" ;;
'--user start agent-ops-cleanup.timer') rm -f "$XDG_CONFIG_HOME/daily-stopped" ;;
'--user enable agent-ops-light-clean.timer agent-ops-deep-clean.timer'|'--user disable agent-ops-light-clean.timer agent-ops-deep-clean.timer')
	for timer in "${@:3}"; do
		link="$XDG_CONFIG_HOME/systemd/user/timers.target.wants/$timer"
		if [[ $2 == enable ]]; then ln -sfn -- "../$timer" "$link"; else rm -f -- "$link"; fi
	done
	;;
'--user start agent-ops-light-clean.timer agent-ops-deep-clean.timer')
	[[ $(readlink "$XDG_CONFIG_HOME/systemd/user/agent-ops-cleanup.timer") == /dev/null ]]
	;;
'--user stop agent-ops-light-clean.timer agent-ops-deep-clean.timer') ;;
'--user disable --now agent-ops-desk-sleep.timer')
	rm -- "$XDG_CONFIG_HOME/systemd/user/timers.target.wants/agent-ops-desk-sleep.timer"
	exit
	;;
'--user is-enabled agent-ops-desk-sleep.timer')
	echo disabled
	exit 1
	;;
'--user is-active agent-ops-desk-sleep.timer')
	echo inactive
	exit 3
	;;
 '--user daemon-reload'|'--user restart agent-ops-dashboard.service') ;;
*) exit 2 ;;
esac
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
dashboard="$units/agent-ops-dashboard.service"
dashboard_preview=$("$root/install.sh" --dashboard-service --dry-run)
grep -Fq 'Would copy the Agent Ops dashboard service without enabling it.' <<<"$dashboard_preview"
[[ ! -e $dashboard ]]
"$root/install.sh" --dashboard-service
[[ -f $dashboard && ! -L $dashboard ]]
cmp "$installed/plugin/systemd/agent-ops-dashboard.service" "$dashboard"
for setting in 'ExecStart=/usr/bin/env uv run --with waitress==3.0.2 --no-project %h/.local/bin/agent-ops dashboard serve --port 8765 --actions' Restart=on-failure RestartSec=3 WantedBy=default.target; do
	grep -Fxq "$setting" "$dashboard"
done
printf '%s\n' changed >>"$installed/plugin/systemd/agent-ops-dashboard.service"
if cmp -s "$installed/plugin/systemd/agent-ops-dashboard.service" "$dashboard"; then exit 1; fi
cp -- "$snapshot/plugin/systemd/agent-ops-dashboard.service" "$installed/plugin/systemd/agent-ops-dashboard.service"
"$root/install.sh" --dashboard-service
cmp "$installed/plugin/systemd/agent-ops-dashboard.service" "$dashboard"
diff -u <(printf '%s\n' '--user daemon-reload' '--user daemon-reload') "$AOPS_SYSTEMCTL_CALLS"
rm -- "$AOPS_SYSTEMCTL_CALLS"
for unit in agent-garden.service agent-garden-refresh.service agent-garden-refresh.timer agent-ops-tick.timer; do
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
[[ -f "$units/agent-garden.service" && ! -L "$units/agent-garden.service" ]]
for unit in agent-ops-workshop.target agent-ops-workshop-health.service agent-ops-workshop-health.timer \
	agent-ops-reap-panes.timer.d/workshop-target.conf; do
	[[ -f "$units/$unit" && ! -L "$units/$unit" ]]
	cmp "$installed/plugin/systemd/$unit" "$units/$unit"
done
[[ ! -e "$units/timers.target.wants/agent-ops-workshop-health.timer" ]]
[[ ! -e "$units/default.target.wants/agent-ops-workshop.target" ]]
for unit in agent-ops-tick.timer agent-ops-reap-panes.timer agent-ops-desk-sleep.timer \
	agent-ops-light-clean.timer agent-ops-deep-clean.timer agent-ops-dashboard.service agent-ops-workshop-health.timer; do
	grep -Eq "^Wants=.*\\b${unit//./\\.}\\b" "$units/agent-ops-workshop.target"
	fragment="$installed/plugin/systemd/$unit"
	if [[ $unit == agent-ops-reap-panes.timer ]]; then
		fragment="$units/$unit.d/workshop-target.conf"
	fi
	grep -Fxq 'PartOf=agent-ops-workshop.target' "$fragment"
done
cmp "$installed/plugin/systemd/agent-garden.service" "$units/agent-garden.service"
printf '%s\n' '# edited snapshot' >>"$installed/plugin/systemd/agent-garden.service"
if cmp -s "$installed/plugin/systemd/agent-garden.service" "$units/agent-garden.service"; then exit 1; fi
"$root/install.sh" systemd
[[ -f "$units/agent-garden.service" && ! -L "$units/agent-garden.service" ]]
cmp "$installed/plugin/systemd/agent-garden.service" "$units/agent-garden.service"
cp -- "$snapshot/plugin/systemd/agent-garden.service" "$installed/plugin/systemd/agent-garden.service"
"$root/install.sh" systemd
cmp "$installed/plugin/systemd/agent-garden.service" "$units/agent-garden.service"
[[ ! -L "$units/timers.target.wants/agent-ops-tick.timer" && ! -e "$units/agent-oversee-startup.service" ]]
[[ $(readlink "$units/timers.target.wants/local-alias.timer") == ../agent-garden-refresh.timer ]]
[[ $(readlink "$units/agent-garden.timer") == /dev/null ]]
cmp "$scratch/timeout.conf" "$units/agent-garden-refresh.service.d/timeout.conf"
[[ $(readlink "$command_link") == "$installed/plugin/scripts/agent-ops" ]]
cmp "$AGENT_RUNS_INSTALL_LOG" "$scratch/calls.before-mismatch"
ln -sfnT "$snapshot/plugin/scripts/agent-ops" "$command_link"

cleanup_preview=$("$root/install.sh" --cleanup-timer --dry-run)
grep -Fq 'Would install Agent Ops cleanup tiers and retire any previous daily timer.' <<<"$cleanup_preview"
[[ ! -e "$units/agent-ops-cleanup.timer" ]]
ln -s -- "../agent-ops-cleanup.timer" "$units/timers.target.wants/agent-ops-cleanup.timer"
ln -s -- "$installed/plugin/systemd/agent-ops-cleanup.service" "$units/agent-ops-cleanup.service"
ln -s -- "$installed/plugin/systemd/agent-ops-cleanup.timer" "$units/agent-ops-cleanup.timer"
mkdir -p "$units/agent-ops-cleanup.service.d"
legacy_override="$units/agent-ops-cleanup.service.d/host-sessions.conf"
cp -- "$scratch/timeout.conf" "$legacy_override"
# Simulate a pre-migration workshop and a running daily cleanup.
rm -- "$units"/agent-ops-{light,deep}-clean.{timer,service}
: >"$AOPS_SYSTEMCTL_CALLS"
if AOPS_DAILY_ACTIVE=1 AOPS_DAILY_BUSY=1 "$root/install.sh" --cleanup-timer; then
	printf '%s\n' 'Migration accepted a running daily cleanup service.' >&2
	exit 1
fi
[[ ! -s $AOPS_SYSTEMCTL_CALLS && ! -e "$units/agent-ops-deep-clean.timer" ]]
[[ $(readlink "$units/agent-ops-cleanup.timer") == "$installed/plugin/systemd/agent-ops-cleanup.timer" ]]

git -C "$root" show HEAD:plugin/hooks/codex/hooks.json >"$snapshot/plugin/hooks/codex/hooks.json"
ln -sfnT -- "$installed/plugin/scripts/agent-ops" "$command_link"
assert_legacy_cleanup() {
	local command timer service enabled unit
	command=$(readlink -- "$command_link")
	timer=$(readlink -- "$units/agent-ops-cleanup.timer")
	service=$(readlink -- "$units/agent-ops-cleanup.service")
	enabled=$(readlink -- "$units/timers.target.wants/agent-ops-cleanup.timer")
	[[ $command == "$installed/plugin/scripts/agent-ops" ]]
	[[ $timer == "$installed/plugin/systemd/agent-ops-cleanup.timer" ]]
	[[ $service == "$installed/plugin/systemd/agent-ops-cleanup.service" ]]
	[[ $enabled == ../agent-ops-cleanup.timer ]]
	cmp "$scratch/timeout.conf" "$legacy_override"
	[[ ! -e "$XDG_CONFIG_HOME/daily-stopped" && ! -e "$units/.agent-ops-daily-cleanup-state" ]]
	[[ ! -e "$units/agent-ops-cleanup.timer.previous" && ! -L "$units/agent-ops-cleanup.timer.previous" ]]
	for unit in agent-ops-{light,deep}-clean.{timer,service}; do
		[[ ! -e "$units/$unit" && ! -L "$units/$unit" && ! -L "$units/timers.target.wants/$unit" ]]
	done
}
if AOPS_DAILY_ACTIVE=1 AOPS_DAILY_BUSY=1 "$root/install.sh" --host none --systemd 2>"$scratch/cleanup-upgrade.error"; then
	printf '%s\n' 'Upgrade accepted a running daily cleanup service.' >&2
	exit 1
fi
grep -Fq 'Daily cleanup is running.' "$scratch/cleanup-upgrade.error"
[[ ! -s $AOPS_SYSTEMCTL_CALLS ]]
assert_legacy_cleanup

if AOPS_DAILY_ACTIVE=1 AOPS_DAILY_RACE=1 "$root/install.sh" --host none 2>"$scratch/cleanup-upgrade.error"; then
	printf '%s\n' 'Upgrade accepted daily cleanup starting during migration.' >&2
	exit 1
fi
grep -Fq 'Daily cleanup started during migration.' "$scratch/cleanup-upgrade.error"
diff -u <(printf '%s\n' '--user stop agent-ops-cleanup.timer' '--user start agent-ops-cleanup.timer') "$AOPS_SYSTEMCTL_CALLS"
assert_legacy_cleanup

: >"$AOPS_SYSTEMCTL_CALLS"
AOPS_DAILY_ACTIVE=1 "$root/install.sh" --host none --systemd
upgraded_command=$(readlink -- "$command_link")
[[ $upgraded_command == "$snapshot/plugin/scripts/agent-ops" ]]
[[ $(readlink "$units/agent-ops-cleanup.timer") == /dev/null ]]
[[ $(readlink "$units/agent-ops-cleanup.timer.previous") == "$installed/plugin/systemd/agent-ops-cleanup.timer" ]]
[[ $(readlink "$units/timers.target.wants/agent-ops-cleanup.timer") == ../agent-ops-cleanup.timer ]]
cmp "$scratch/timeout.conf" "$legacy_override"
diff -u <(printf '%s\n' '--user stop agent-ops-cleanup.timer' '--user daemon-reload' '--user daemon-reload' \
	'--user enable agent-ops-light-clean.timer agent-ops-deep-clean.timer' \
	'--user start agent-ops-light-clean.timer agent-ops-deep-clean.timer') "$AOPS_SYSTEMCTL_CALLS"
for unit in agent-ops-{light,deep}-clean.{timer,service}; do
	[[ -f "$units/$unit" && ! -L "$units/$unit" ]]
	cmp "$snapshot/plugin/systemd/$unit" "$units/$unit"
done

# A plain install updates existing workshop units and installs missing definitions.
: >"$AOPS_SYSTEMCTL_CALLS"
sed -i '/^PartOf=agent-ops-workshop.target$/d' "$installed/plugin/systemd/agent-ops-dashboard.service"
cp "$installed/plugin/systemd/agent-ops-dashboard.service" "$dashboard"
rm -- "$units/agent-ops-workshop.target" "$units/agent-ops-workshop-health.service" \
	"$units/agent-ops-workshop-health.timer" "$units/agent-ops-reap-panes.timer.d/workshop-target.conf"
"$root/install.sh" --host none
cmp "$snapshot/plugin/systemd/agent-ops-dashboard.service" "$dashboard"
for unit in agent-ops-workshop.target agent-ops-workshop-health.service agent-ops-workshop-health.timer \
	agent-ops-reap-panes.timer.d/workshop-target.conf; do
	[[ ! -L "$units/$unit" ]]
	cmp "$snapshot/plugin/systemd/$unit" "$units/$unit"
done
diff -u <(printf '%s\n' '--user daemon-reload' \
	'--user enable agent-ops-light-clean.timer agent-ops-deep-clean.timer' \
	'--user start agent-ops-light-clean.timer agent-ops-deep-clean.timer') "$AOPS_SYSTEMCTL_CALLS"
[[ $(readlink "$units/agent-ops-cleanup.timer") == /dev/null ]]
: >"$AOPS_SYSTEMCTL_CALLS"
AOPS_DASHBOARD_ACTIVE=1 "$root/install.sh" --cli-only
grep -Fxq -- '--user restart agent-ops-dashboard.service' "$AOPS_SYSTEMCTL_CALLS"

escalate_preview=$("$root/install.sh" --garden-escalate-timer --dry-run)
grep -Fq 'Would link Agent Ops garden escalation units without enabling the timer.' <<<"$escalate_preview"
[[ ! -e "$units/agent-garden-escalate.timer" ]]
"$root/install.sh" --garden-escalate-timer
[[ $(readlink "$units/agent-garden-escalate.service") == "$snapshot/plugin/systemd/agent-garden-escalate.service" ]]
[[ $(readlink "$units/agent-garden-escalate.timer") == "$snapshot/plugin/systemd/agent-garden-escalate.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-garden-escalate.timer" ]]
grep -Fxq 'ExecStart=%h/.local/bin/agent-ops garden --since 2h --escalate agent-practice' "$root/plugin/systemd/agent-garden-escalate.service"
grep -Fq -- '--prune' "$root/plugin/systemd/agent-garden.service"
if grep -Fq -- '--prune' "$root/plugin/systemd/agent-garden-refresh.service" \
	"$root/plugin/systemd/agent-garden-escalate.service"; then
	printf '%s\n' 'Only agent-garden.service may pass --prune.' >&2
	exit 1
fi
grep -Fxq 'OnStartupSec=20min' "$root/plugin/systemd/agent-garden-escalate.timer"
grep -Fxq 'OnUnitActiveSec=2h' "$root/plugin/systemd/agent-garden-escalate.timer"
ln -sfnT -- ../agent-garden-escalate.timer "$units/timers.target.wants/agent-garden-escalate.timer"
ln -sfnT -- "$installed/plugin/systemd/agent-garden-escalate.service" "$units/agent-garden-escalate.service"
ln -sfnT -- "$installed/plugin/systemd/agent-garden-escalate.timer" "$units/agent-garden-escalate.timer"
"$root/install.sh" --systemd
[[ $(readlink "$units/agent-garden-escalate.service") == "$snapshot/plugin/systemd/agent-garden-escalate.service" ]]
[[ $(readlink "$units/agent-garden-escalate.timer") == "$snapshot/plugin/systemd/agent-garden-escalate.timer" ]]
"$root/install.sh" --uninstall --garden-escalate-timer
[[ ! -e "$units/agent-garden-escalate.service" ]]
[[ ! -e "$units/agent-garden-escalate.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-garden-escalate.timer" ]]
"$root/install.sh" --garden-escalate-timer
ln -sfnT -- ../agent-garden-escalate.timer "$units/timers.target.wants/agent-garden-escalate.timer"

sleep_preview=$("$root/install.sh" --desk-sleep-timer --dry-run)
grep -Fq 'Would link Agent Ops desk sleep units without enabling the timer.' <<<"$sleep_preview"
[[ ! -e "$units/agent-ops-desk-sleep.timer" ]]
"$root/install.sh" --desk-sleep-timer
[[ $(readlink "$units/agent-ops-desk-sleep.service") == "$snapshot/plugin/systemd/agent-ops-desk-sleep.service" ]]
[[ $(readlink "$units/agent-ops-desk-sleep.timer") == "$snapshot/plugin/systemd/agent-ops-desk-sleep.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-ops-desk-sleep.timer" ]]
grep -Fxq 'ExecStart=%h/.local/bin/agent-ops desks sleep' "$root/plugin/systemd/agent-ops-desk-sleep.service"
grep -Fxq 'ExecStart=%h/.local/bin/agent-ops oversee --rotate' "$root/plugin/systemd/agent-oversee-rotate.service"
if ! grep -Fxq 'OnCalendar=*:0/5' "$root/plugin/systemd/agent-oversee-rotate.timer"; then
	printf '%s\n' 'The dedicated rotation timer must check for completed handoffs every five minutes.' >&2
	exit 1
fi
if grep -Fq 'oversee --rotate' "$root/plugin/systemd/agent-ops-tick.service"; then exit 1; fi
grep -Fxq 'OnCalendar=*:0/5' "$root/plugin/systemd/agent-ops-desk-sleep.timer"
ln -sfnT -- ../agent-ops-desk-sleep.timer "$units/timers.target.wants/agent-ops-desk-sleep.timer"
ln -sfnT -- "$installed/plugin/systemd/agent-ops-desk-sleep.service" "$units/agent-ops-desk-sleep.service"
ln -sfnT -- "$installed/plugin/systemd/agent-ops-desk-sleep.timer" "$units/agent-ops-desk-sleep.timer"
"$root/install.sh" --systemd
[[ $(readlink "$units/agent-ops-desk-sleep.service") == "$snapshot/plugin/systemd/agent-ops-desk-sleep.service" ]]
[[ $(readlink "$units/agent-ops-desk-sleep.timer") == "$snapshot/plugin/systemd/agent-ops-desk-sleep.timer" ]]
"$root/install.sh" --disable-desk-sleep
[[ ! -e "$units/timers.target.wants/agent-ops-desk-sleep.timer" ]]
[[ -f "$units/.agent-ops-desk-sleep-disabled" ]]
# A target Wants= can request even a disabled unit. Check systemd's start condition.
grep -Eq '^Wants=.*\bagent-ops-desk-sleep\.timer\b' "$units/agent-ops-workshop.target"
condition=$(grep -Fx 'ConditionPathExists=!%E/systemd/user/.agent-ops-desk-sleep-disabled' \
	"$units/agent-ops-desk-sleep.timer")
if command -v systemd-analyze >/dev/null; then
	if systemd-analyze --user condition "$condition"; then
		printf '%s\n' 'Workshop start would activate the opted-out desk sleep timer.' >&2
		exit 1
	fi
fi
rm -- "$units/.agent-ops-desk-sleep-disabled"
if command -v systemd-analyze >/dev/null; then
	systemd-analyze --user condition "$condition"
fi

# Give the test manager its own cgroup, bus, config, and unit search path.
if [[ -x /usr/lib/systemd/systemd ]] && command -v dbus-run-session >/dev/null &&
	/usr/bin/systemctl --user show --property=Version >/dev/null 2>&1; then
	(
		manager_root=$(mktemp -d /tmp/aops-manager.XXXXXXXX)
		trap 'chmod -R u+rwx "$manager_root"; rm -rf -- "$manager_root"' EXIT
		mkdir -p "$manager_root/run" "$manager_root/config/systemd/user" "$manager_root/units"
		cp "$units/agent-ops-workshop.target" "$units/agent-ops-desk-sleep.timer" "$manager_root/units/"
		printf '[Unit]\nDescription=Smoke test default target\n' >"$manager_root/units/default.target"
		printf '[Service]\nExecStart=/usr/bin/true\n' >"$manager_root/units/agent-ops-desk-sleep.service"
		systemd-run --user --wait --pipe --collect --property=Delegate=yes \
			--property=RuntimeMaxSec=30s \
			--setenv="XDG_RUNTIME_DIR=$manager_root/run" \
			--setenv="XDG_CONFIG_HOME=$manager_root/config" \
			--setenv="SYSTEMD_UNIT_PATH=$manager_root/units:/usr/lib/systemd/user" \
			/usr/bin/dbus-run-session -- /usr/bin/bash -eu <<'BASH'
notify_sock="$XDG_RUNTIME_DIR/sd-notify.sock"
ready_fifo="$XDG_RUNTIME_DIR/sd-notify.fifo"
mkfifo "$ready_fifo"
python3 -B -c '
import socket, sys
sock_path, fifo_path = sys.argv[1], sys.argv[2]
with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
    s.bind(sock_path)
    s.settimeout(10.0)
    with open(fifo_path, "w") as f:
        f.write("bound\n")
        f.flush()
    while True:
        data = s.recv(4096).decode("utf-8", "replace")
        if "READY=1" in data.splitlines():
            break
' "$notify_sock" "$ready_fifo" &
waiter=$!
read -r _ <"$ready_fifo"
NOTIFY_SOCKET="$notify_sock" /usr/lib/systemd/systemd --user --log-target=console &
manager=$!
trap 'kill "$manager" "$waiter" 2>/dev/null || :; wait "$manager" || :' EXIT
wait "$waiter"
/usr/bin/systemctl --user show --property=Version >/dev/null
marker="$XDG_CONFIG_HOME/systemd/user/.agent-ops-desk-sleep-disabled"
touch "$marker"
/usr/bin/systemctl --user start agent-ops-workshop.target
[[ $(/usr/bin/systemctl --user show --property=ActiveState --value agent-ops-desk-sleep.timer) == inactive ]]
/usr/bin/systemctl --user stop agent-ops-workshop.target
rm -- "$marker"
/usr/bin/systemctl --user start agent-ops-workshop.target
/usr/bin/systemctl --user is-active agent-ops-desk-sleep.timer
/usr/bin/systemctl --user exit
BASH
	)
else
	printf '%s\n' 'Skipping disposable workshop user manager: systemd user session or D-Bus unavailable.'
fi
"$root/install.sh" --uninstall --desk-sleep-timer
[[ ! -e "$units/agent-ops-desk-sleep.service" ]]
[[ ! -e "$units/agent-ops-desk-sleep.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-ops-desk-sleep.timer" ]]
"$root/install.sh" --desk-sleep-timer
ln -sfnT -- ../agent-ops-desk-sleep.timer "$units/timers.target.wants/agent-ops-desk-sleep.timer"

maintenance_preview=$("$root/install.sh" --maintenance-timer --dry-run)
grep -Fq 'Would link Agent Ops maintenance units without enabling the timer.' <<<"$maintenance_preview"
[[ ! -e "$units/agent-ops-maintenance.timer" ]]
"$root/install.sh" --maintenance-timer
[[ $(readlink "$units/agent-ops-maintenance.service") == "$snapshot/plugin/systemd/agent-ops-maintenance.service" ]]
[[ $(readlink "$units/agent-ops-maintenance.timer") == "$snapshot/plugin/systemd/agent-ops-maintenance.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-ops-maintenance.timer" ]]
grep -Fxq 'ExecStart=%h/.local/bin/agent-ops maintenance run --all' "$root/plugin/systemd/agent-ops-maintenance.service"
grep -Fxq 'OnCalendar=*-*-* 06:15:00' "$root/plugin/systemd/agent-ops-maintenance.timer"
grep -Fxq 'RandomizedDelaySec=10min' "$root/plugin/systemd/agent-ops-maintenance.timer"
grep -Fxq 'TimeoutStartSec=600' "$root/plugin/systemd/agent-ops-maintenance.service"
if grep -Fq -- '--prune' "$root/plugin/systemd/agent-ops-maintenance.service"; then
	printf '%s\n' 'The maintenance timer must not prune.' >&2
	exit 1
fi

sprawl_service="$units/agent-sprawl-full-scan.service"
sprawl_timer="$units/agent-sprawl-full-scan.timer"
sprawl_wants="$units/timers.target.wants/agent-sprawl-full-scan.timer"
sprawl_preview=$("$root/install.sh" --sprawl-full-scan-timer --dry-run)
grep -Fq 'Would copy Agent Ops weekly full Sprawl scan units without enabling the timer.' <<<"$sprawl_preview"
[[ ! -e $sprawl_service && ! -e $sprawl_timer ]]
"$root/install.sh" --sprawl-full-scan-timer
[[ -f $sprawl_service && ! -L $sprawl_service ]]
[[ -f $sprawl_timer && ! -L $sprawl_timer ]]
cmp "$snapshot/plugin/systemd/agent-sprawl-full-scan.service" "$sprawl_service"
cmp "$snapshot/plugin/systemd/agent-sprawl-full-scan.timer" "$sprawl_timer"
[[ ! -e $sprawl_wants ]]
rm -- "$sprawl_service" "$sprawl_timer"
cp -- "$root/plugin/hooks/codex/hooks.json" "$snapshot/plugin/hooks/codex/hooks.json"
"$root/install.sh" --host none --sprawl-full-scan-timer
[[ -f $sprawl_service && ! -L $sprawl_service ]]
[[ -f $sprawl_timer && ! -L $sprawl_timer ]]
cmp "$snapshot/plugin/systemd/agent-sprawl-full-scan.service" "$sprawl_service"
cmp "$snapshot/plugin/systemd/agent-sprawl-full-scan.timer" "$sprawl_timer"
[[ ! -e $sprawl_wants ]]
sprawl_source="$root/plugin/systemd/agent-sprawl-full-scan.service"
sprawl_probe="$scratch/sprawl-probe"
sprawl_result="$sprawl_probe/agent-ops/sprawl-full/sample-repo.json"
mkdir -p "$sprawl_probe/sample-repo" "$sprawl_probe/bin" "${sprawl_result%/*}"
cat >"$sprawl_probe/bin/wait-for-cpu" <<'SH'
#!/bin/sh
exit 0
SH
cat >"$sprawl_probe/bin/agent-practice-sprawl" <<'SH'
#!/bin/sh
printf '%s\n' '{"scan": "new"}'
exit "$AOPS_SCAN_STATUS"
SH
cat >"$sprawl_probe/bin/mv" <<'SH'
#!/bin/sh
printf '%s\n' 'stub mv failed' >&2
exit 1
SH
chmod +x "$sprawl_probe/bin/"{wait-for-cpu,agent-practice-sprawl,mv}
sprawl_cmd=$(sed -n "s|^ExecStart=/bin/sh -c '\(.*\)'$|\1|p" "$sprawl_source")
sprawl_cmd=${sprawl_cmd//%S/"\"\$1\""}
sprawl_cmd=${sprawl_cmd//%h\/.local\/bin/"\"\$1/bin\""}
printf '%s\n' '{"scan": "previous"}' >"$sprawl_result"
grep -Fxq 'SuccessExitStatus=1' "$sprawl_source"
for scan_status in 0 1; do
	sprawl_status=0
	PATH="$sprawl_probe/bin:$PATH" AOPS_SCAN_STATUS=$scan_status SPRAWL_SCAN_ROOT="$sprawl_probe/sample-repo" /bin/sh -c "$sprawl_cmd" sh "$sprawl_probe" \
		2>"$sprawl_probe/stderr" || sprawl_status=$?
	grep -Fxq 'stub mv failed' "$sprawl_probe/stderr"
	if [[ $sprawl_status != 2 ]]; then
		printf 'Expected publication failure (2) after scan status %s, got %s\n' "$scan_status" "$sprawl_status" >&2
		exit 1
	fi
	cmp "$sprawl_result" <(printf '%s\n' '{"scan": "previous"}')
done
grep -Fxq 'OnCalendar=Sun *-*-* 03:30:00' "$sprawl_timer"
grep -Fxq 'TimeoutStartSec=1380' "$sprawl_service"
printf '%s\n' '# drift' >>"$sprawl_service"
printf '%s\n' '# drift' >>"$sprawl_timer"
"$root/install.sh" --systemd
cmp "$snapshot/plugin/systemd/agent-sprawl-full-scan.service" "$sprawl_service"
cmp "$snapshot/plugin/systemd/agent-sprawl-full-scan.timer" "$sprawl_timer"
# An install refreshes copied, enabled units even when no other unit is linked.
copied="$scratch/copied-only"
mkdir -p "$copied/systemd/user/timers.target.wants"
cp -- "$sprawl_service" "$sprawl_timer" "$copied/systemd/user/"
printf '%s\n' '# drift' >>"$copied/systemd/user/agent-sprawl-full-scan.service"
ln -s ../agent-sprawl-full-scan.timer "$copied/systemd/user/timers.target.wants/"
XDG_CONFIG_HOME="$copied" "$root/install.sh" --host none
cmp "$snapshot/plugin/systemd/agent-sprawl-full-scan.service" "$copied/systemd/user/agent-sprawl-full-scan.service"
[[ $(readlink -- "$copied/systemd/user/timers.target.wants/agent-sprawl-full-scan.timer") == ../agent-sprawl-full-scan.timer ]]
printf '%s\n' '# custom' >"$sprawl_service"
"$root/install.sh" --uninstall --sprawl-full-scan-timer
[[ -f $sprawl_service && ! -L $sprawl_service ]]
grep -Fxq '# custom' "$sprawl_service"
[[ ! -e $sprawl_timer ]]
"$root/install.sh" --sprawl-full-scan-timer
ln -sfnT -- ../agent-sprawl-full-scan.timer "$sprawl_wants"
[[ -L $sprawl_wants ]]
"$root/install.sh" --uninstall --sprawl-full-scan-timer
[[ ! -e $sprawl_service && ! -e $sprawl_timer && ! -e $sprawl_wants ]]
"$root/install.sh" --sprawl-full-scan-timer
ln -sfnT -- ../agent-sprawl-full-scan.timer "$sprawl_wants"

grep -Fxq 'ExecStart=%h/.local/bin/agent-ops tick-runner' "$root/plugin/systemd/agent-ops-tick.service"
if grep -Fq -- '--skip-messages' "$root/plugin/systemd/agent-ops-tick.service"; then
	printf '%s\n' 'agent-ops-tick.service must not pass --skip-messages to handoff deliver.' >&2
	exit 1
fi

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
    case ["workspace", "create", *_] | ["tab", "create", *_]:
        result["root_pane"] = {"workspace_id": "w1", "pane_id": "w1:p2"}
    case ["agent", "start", name, *_]:
        if name in agents.values():
            print('{"error":{"code":"agent_name_taken"}}')
            sys.exit(1)
        agents["w1:p2"] = name
    case ["agent", "read", *_]:
        print("Claude Code\n────────\n> \n────────")
        sys.exit(0)
    case ["agent", "get", name, *_]:
        pane = name if name in agents else next((p for p, n in agents.items() if n == name), "w1:p2")
        result["agent"] = {"workspace_id": "w1", "pane_id": pane, "name": name, "agent": "agy", "agent_status": "working"}
    case ["agent", "rename", target, name]:
        pane = target if target in agents else next(p for p in agents if agents[p] == target)
        agents[pane] = "" if name == "--clear" else name
    case ["pane", "close", pane]:
        del agents[pane]
    case ["agent", "prompt", name, pointer]:
        assert name in agents.values()
        prompt = Path(pointer.removeprefix("Read ").removesuffix(" and follow it."))
        body = prompt.read_text()
        if name in ("oversee", "ovr-sm"):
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

: >"$AOPS_HERDR_CALLS"
printf '%s\n' '{"w1:p1":"ovr-sm"}' >"$AOPS_HERDR_STATE"
printf '%s\n' '{"sm:ovr":{"pane_id":"w1:p1","started_at":1}}' >"$state/oversee-sessions.json"
printf '%s\n' 'Continue the smoke test handoff.' >"$state/prompts/handoff-ovr-sm.md"
AOPS_HERDR_LABEL=sm:ovr "$rotation_cli" oversee sm --rotate --handoff-pane w1:p1 \
	--kind agy --model gemini-4-neon-low --cwd "$scratch" >/dev/null
jq -se '[.[] | select(.[0:2] == ["agent","start"])] | length >= 1 and all(.[]; index("--kind") as $k | index("--model") as $m | .[$k+1] == "agy" and .[$m+1] == "gemini-4-neon-low")' \
	"$AOPS_HERDR_CALLS" >/dev/null

: >"$AOPS_HERDR_CALLS"
"$rotation_cli" chat neon-topic --kind agy --model gemini-4-neon-low --no-focus >/dev/null
jq -se '[.[] | select(.[0:2] == ["agent","start"])] | length == 1 and all(.[]; index("--kind") as $k | index("--model") as $m | .[$k+1] == "agy" and .[$m+1] == "gemini-4-neon-low")' \
	"$AOPS_HERDR_CALLS" >/dev/null
jq -se '[.[] | select(.[0:2] == ["notification","show"])] | length == 1 and .[0][2] == "oversee-int-neon-topic" and .[0][3] == "--sound" and .[0][4] == "request"' \
	"$AOPS_HERDR_CALLS" >/dev/null
chat_prompt=$(jq -sr '[.[] | select(.[0:2] == ["agent","prompt"])][0][3]' "$AOPS_HERDR_CALLS")
chat_prompt=${chat_prompt#Read }
chat_prompt=${chat_prompt% and follow it.}
grep -Fq 'Owner chat session (not a normal worker)' "$chat_prompt"
grep -Fq 'agent-ops handoff add oversee "<title>" "<message>"' "$chat_prompt"
grep -Fq 'herdr notification show "oversee-int-neon-topic" --sound request --body' "$chat_prompt"
if AGENT_OPS_DISPATCH_ID=d-work AGENT_OPS_MODE=research "$rotation_cli" handoff add oversee "Blocked" "Worker" >/dev/null 2>&1; then
	exit 1
fi
AGENT_OPS_CHAT_SUBJECT=neon-topic AGENT_OPS_DISPATCH_ID=d-chat AGENT_OPS_MODE=research \
	"$rotation_cli" handoff add oversee "Chat order" "Route from isolated install" >/dev/null
chat_brief_out=$(
	AGENT_OPS_CHAT_SUBJECT=neon-topic AGENT_OPS_DISPATCH_ID=d-chat AGENT_OPS_MODE=research \
		"$rotation_cli" brief add --division oversee --title "Chat note" --summary "Ledger only"
)
grep -Fq 'does not wake oversee' <<<"$chat_brief_out"

refresh="$root/plugin/systemd/agent-garden-refresh.service"
refresh_timer="$root/plugin/systemd/agent-garden-refresh.timer"
tick_timer="$root/plugin/systemd/agent-ops-tick.timer"
grep -Fxq 'OnUnitActiveSec=30min' "$refresh_timer"
grep -Fxq 'ExecStart=%h/.local/bin/agent-ops garden --since 24h' "$refresh"
grep -Fxq 'OnUnitActiveSec=30s' "$tick_timer"
grep -Fxq 'AccuracySec=5s' "$tick_timer"
: >"$AOPS_SYSTEMCTL_CALLS"
"$root/install.sh" --host none --uninstall --cleanup-timer --garden-escalate-timer --desk-sleep-timer --maintenance-timer --sprawl-full-scan-timer
[[ $(readlink "$units/agent-ops-cleanup.service") == "$installed/plugin/systemd/agent-ops-cleanup.service" ]]
[[ $(readlink "$units/agent-ops-cleanup.timer") == "$installed/plugin/systemd/agent-ops-cleanup.timer" ]]
[[ $(readlink "$units/timers.target.wants/agent-ops-cleanup.timer") == ../agent-ops-cleanup.timer ]]
[[ ! -e "$units/agent-ops-cleanup.timer.previous" ]]
cmp "$scratch/timeout.conf" "$legacy_override"
for unit in agent-ops-{light,deep}-clean.{timer,service}; do
	[[ ! -e "$units/$unit" && ! -e "$units/timers.target.wants/$unit" ]]
done
diff -u <(printf '%s\n' '--user stop agent-ops-light-clean.timer agent-ops-deep-clean.timer' \
	'--user disable agent-ops-light-clean.timer agent-ops-deep-clean.timer' \
	'--user daemon-reload' '--user daemon-reload' '--user start agent-ops-cleanup.timer') <(head -n 5 "$AOPS_SYSTEMCTL_CALLS")
rm -- "$units/agent-ops-cleanup.timer" "$units/agent-ops-cleanup.service" \
	"$units/timers.target.wants/agent-ops-cleanup.timer" "$legacy_override"
[[ ! -e "$units/agent-ops-desk-sleep.service" ]]
[[ ! -e "$units/agent-ops-desk-sleep.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-ops-desk-sleep.timer" ]]
[[ ! -e "$units/agent-garden-escalate.service" ]]
[[ ! -e "$units/agent-garden-escalate.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-garden-escalate.timer" ]]
[[ ! -e "$units/agent-ops-desk-sleep.service" ]]
[[ ! -e "$units/agent-ops-desk-sleep.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-ops-desk-sleep.timer" ]]
[[ ! -e "$units/agent-ops-maintenance.service" ]]
[[ ! -e "$units/agent-ops-maintenance.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-ops-maintenance.timer" ]]
[[ ! -e "$units/agent-sprawl-full-scan.service" ]]
[[ ! -e "$units/agent-sprawl-full-scan.timer" ]]
[[ ! -e "$units/timers.target.wants/agent-sprawl-full-scan.timer" ]]
[[ ! -L "$command_link" ]]

rm -rf -- "$XDG_DATA_HOME/agent-practices"
herdr_integration_log="$scratch/herdr-integration.log"
cat >"$scratch/hosts/herdr" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$AOPS_HERDR_INTEGRATION_LOG"
SH
chmod +x "$scratch/hosts/herdr"
export AOPS_HERDR_INTEGRATION_LOG="$herdr_integration_log"
: >"$herdr_integration_log"
dry_herdr=$("$root/install.sh" --host agy --dry-run)
grep -Fxq 'Would run herdr integration install antigravity-cli.' <<<"$dry_herdr"
[[ ! -s "$herdr_integration_log" ]]
"$root/install.sh" --host claude,grok,agy --skip-cli
grep -Fxq 'integration install claude' "$herdr_integration_log"
grep -Fxq 'integration install grok' "$herdr_integration_log"
grep -Fxq 'integration install antigravity-cli' "$herdr_integration_log"
: >"$herdr_integration_log"
"$root/install.sh" --host claude --uninstall --skip-cli
[[ ! -s "$herdr_integration_log" ]]

# Keep rollback and directly referenced revisions even without host CLIs.
providers=${snapshot%/*}
history="$providers/.install-revisions"
rm -- "$history"
rollback=$(printf '%040d' 11)
claude_ref=$(printf '%040d' 12)
codex_ref=$(printf '%040d' 13)
grok_ref=$(printf '%040d' 14)
agy_ref=$(printf '%040d' 15)
unit_ref=$(printf '%040d' 16)
stale=$(printf '%040d' 17)
symlink=$(printf '%040d' 18)
cli_ref=$(printf '%040d' 19)
live_ref=$(printf '%040d' 20)
mkdir -p "$HOME/.claude/plugins" "$GROK_HOME/installed-plugins" "$HOME/.gemini/config" "$HOME/.local/bin"
for id in "$rollback" "$claude_ref" "$codex_ref" "$grok_ref" "$agy_ref" "$unit_ref" "$stale" "$cli_ref" "$live_ref"; do
	mkdir -p "$providers/$id/plugin/scripts" "$providers/agy/$id"
done
mkdir "$providers/unmanaged" "$providers/agy/unmanaged"
ln -s -- "$providers/unmanaged" "$providers/$symlink"
ln -s -- "$providers/$rollback/plugin/scripts/agent-ops" "$command_link"
ln -s -- "$providers/$cli_ref/plugin/scripts/agent-ops" "$HOME/.local/bin/agent-ops"
jq -n --arg path "$providers/$claude_ref" '{example:{installLocation:$path}}' >"$HOME/.claude/plugins/known_marketplaces.json"
printf '\n[marketplaces.retention_test]\nsource = "%s"\n' "$providers/$codex_ref/plugin" >>"$CODEX_HOME/config.toml"
jq -n --arg path "$providers/$grok_ref/plugin" '{source:$path}' >"$GROK_HOME/installed-plugins/registry.json"
jq -n --arg path "$providers/agy/$agy_ref" '{imports:[{source:$path}]}' >"$HOME/.gemini/config/import_manifest.json"
for host in claude codex grok agy; do mv -- "$scratch/hosts/$host" "$scratch/$host"; done

"$root/install.sh" --cli-only --dry-run
[[ -d $providers/$stale && -d $providers/agy/$stale && ! -e $history ]]
if AOPS_SYSTEMCTL_STATUS=9 "$root/install.sh" --cli-only --revision "$revision" --systemd; then exit 1; fi
[[ -d $providers/$stale && -d $providers/agy/$stale && ! -e $history ]]
ln -sfnT -- "$providers/$rollback/plugin/scripts/agent-ops" "$command_link"
ln -s -- "../../../../data/agent-practices/host-providers/agent-practice-ops/$unit_ref/plugin/systemd/test.timer" \
	"$units/timers.target.wants/test.timer"

cat >"$scratch/hosts/ps" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$AOPS_INSTALL_PROCESSES"
SH
chmod +x "$scratch/hosts/ps"
export AOPS_INSTALL_PROCESSES=''

"$root/install.sh" --cli-only
read -r installed_revisions <"$history"
[[ $installed_revisions == "$revision $rollback" && -d $snapshot && -d $providers/agy/$revision ]]
[[ -d $providers/$stale && -d $providers/agy/$stale ]]
grep -Eq "^$stale [0-9]+$" "$history"

# A nine-day-old agent extends the window. A non-agent process does not.
now=$(date +%s)
sed -i -e "s/^$stale .*/$stale $((now - 10 * 86400))/" \
	-e "s/^$live_ref .*/$live_ref $((now - 8 * 86400))/" "$history"
AOPS_INSTALL_PROCESSES=$'777600 grok\n60 claude\n1728000 unrelated' "$root/install.sh" --cli-only
[[ ! -e $providers/$stale && ! -e $providers/agy/$stale ]]
[[ -d $providers/$live_ref && -d $providers/agy/$live_ref ]]
"$root/install.sh" --cli-only
[[ ! -e $providers/$live_ref && ! -e $providers/agy/$live_ref ]]
for id in "$rollback" "$claude_ref" "$codex_ref" "$grok_ref" "$agy_ref" "$unit_ref" "$cli_ref"; do
	[[ -d $providers/$id && -d $providers/agy/$id ]]
done
[[ -L $providers/$symlink && -d $providers/unmanaged && -d $providers/agy/unmanaged ]]

# A depth-one checkout has no parent. Use a distinct fixture revision in
# the disposable clone so the retention assertions still exercise two IDs.
rollback_repo="$root"
if ! older=$(git -C "$root" rev-parse --verify --quiet HEAD^); then
	rollback_repo="$scratch/moved-checkout"
	older=$(git -C "$rollback_repo" -c user.name=Smoke -c user.email=smoke@example.com \
		commit-tree 'HEAD^{tree}' -m 'Isolated rollback fixture')
fi
"$rollback_repo/install.sh" --cli-only --revision "$older"
read -r installed_revisions <"$history"
[[ $installed_revisions == "$older $revision" && -d $snapshot && -d $providers/agy/$revision ]]
grep -Eq "^$revision [0-9]+$" "$history"
[[ -d $providers/$rollback && -d $providers/agy/$rollback ]]

# End-to-end pre-install and post-install gates with rollback in enforce mode.
# Verify both fixture commits through the real full-profile runner. The
# disposable project's ci checks its installer and CLI without recursing here.
verify_gate_fixture() {
	python3 -IB - "$gate_repo" "$1" <<'PYCODE'
import sys
from pathlib import Path
repo, commit = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(repo / "plugin/scripts"))
from agent_ops.commands import make_runner
from agent_ops.verification_batch import tracked_batch
from agent_ops.verification_batch_checks import verify
from agent_ops.verification_release import require_full
batch = tracked_batch(repo, "master", make_runner("git"))
if batch is None or batch.tip() != commit:
    sys.exit("Unexpected fixture revision")
result = verify(batch, commit)
if not result.passed:
    sys.exit(result.log.read_text())
if not require_full(repo, commit):
    sys.exit("Fixture must enforce full verification")
PYCODE
}

ln -s -- "$just_bin" "$scratch/hosts/just"
gate_origin="$scratch/gate-origin.git"
gate_repo="$scratch/gate-repo"
git init -q --bare --initial-branch=master "$gate_origin"
# The local bare origin must receive a complete history, including in shallow CI.
git init -q --initial-branch=master "$gate_repo"
git -C "$root" archive HEAD | tar -x -C "$gate_repo"
git -C "$gate_repo" config user.email "smoke@example.com"
git -C "$gate_repo" config user.name "Smoke"
git -C "$gate_repo" remote add origin "$gate_origin"
git -C "$gate_repo" add -f .
git -C "$gate_repo" commit -q -m "gate fixture base"
cp -- "$root/scripts/install.bash" "$gate_repo/scripts/install.bash"
cp -- "$root"/plugin/scripts/agent_ops/verification*.py "$gate_repo/plugin/scripts/agent_ops/"
git -C "$gate_repo" rm -q -rf docs/plans docs/features || true
mkdir -p "$gate_repo/docs/plans"
cat >"$gate_repo/docs/plans/gate-smoke.md" <<'MD'
# Gate smoke plan

## Units

| id | title |
| --- | --- |
| 1 | Live help |

## Acceptance contract

```toml
[[unit]]
id = "1"
title = "Live help"
check = [
  { kind = "path", path = "install.sh" },
  { kind = "live", argv = ["agent-ops", "--help"], expect = "usage:" },
]
```
MD
cat >"$gate_repo/justfile" <<'JUST'
ci:
    bash -n install.sh
    bash -n scripts/install.bash
    plugin/scripts/agent-ops --help
JUST
git -C "$gate_repo" add justfile scripts/install.bash plugin/scripts/agent_ops/ docs/plans/gate-smoke.md
git -C "$gate_repo" commit -q -m "gate smoke v1"
gate_v1=$(git -C "$gate_repo" rev-parse HEAD)
git -C "$gate_repo" push -q origin HEAD:refs/heads/master
git -C "$gate_repo" remote set-head origin master

gate_state="$scratch/gate-state"
gate_cfg="$scratch/gate-config"
gate_data="$scratch/gate-data"
gate_bin="$scratch/gate-bin"
mkdir -p "$gate_cfg/agent-ops" "$gate_bin"
printf '%s\n' 'mode = "enforce"' >"$gate_cfg/agent-ops/config.toml"

XDG_STATE_HOME="$gate_state" "$root/plugin/scripts/agent-ops" plan links add \
	--repo "$gate_repo" --commit "$gate_v1" --plan docs/plans/gate-smoke.md \
	--unit 1 --dispatch d-smoke >/dev/null

verify_gate_fixture "$gate_v1"

# Missing --delivers must be refused before writing anything.
if AOPS_SKIP_INSTALL_GATES=0 XDG_STATE_HOME="$gate_state" XDG_CONFIG_HOME="$gate_cfg" \
	XDG_DATA_HOME="$gate_data" AGENT_RUNS_BIN_DIR="$gate_bin" \
	"$gate_repo/install.sh" --cli-only; then
	printf '%s\n' 'Installer accepted missing --delivers in enforce mode.' >&2
	exit 1
fi
[[ ! -e "$gate_bin/agent-ops" ]]

# Valid pushed commit with --delivers passes pre-install and post-install gates.
AOPS_SKIP_INSTALL_GATES=0 XDG_STATE_HOME="$gate_state" XDG_CONFIG_HOME="$gate_cfg" \
	XDG_DATA_HOME="$gate_data" AGENT_RUNS_BIN_DIR="$gate_bin" \
	"$gate_repo/install.sh" --cli-only --delivers docs/plans/gate-smoke.md
[[ $(readlink -- "$gate_bin/agent-ops") == "$gate_data/agent-practices/host-providers/agent-practice-ops/$gate_v1/plugin/scripts/agent-ops" ]]

# A failing live check on v2 must roll back to v1 and file a blocker brief.
sed -i 's/expect = "usage:"/expect = "NEVER_MATCHES_LIVE_OUTPUT"/' "$gate_repo/docs/plans/gate-smoke.md"
git -C "$gate_repo" add docs/plans/gate-smoke.md
git -C "$gate_repo" commit -q -m "gate smoke v2 bad live"
gate_v2=$(git -C "$gate_repo" rev-parse HEAD)
git -C "$gate_repo" push -q origin HEAD:refs/heads/master
git -C "$gate_repo" remote set-head origin master
XDG_STATE_HOME="$gate_state" "$root/plugin/scripts/agent-ops" plan links add \
	--repo "$gate_repo" --commit "$gate_v2" --plan docs/plans/gate-smoke.md \
	--unit 1 --dispatch d-smoke-2 >/dev/null

# The previous receipt cannot authorize the new commit.
if AOPS_SKIP_INSTALL_GATES=0 XDG_STATE_HOME="$gate_state" XDG_CONFIG_HOME="$gate_cfg" \
	XDG_DATA_HOME="$gate_data" AGENT_RUNS_BIN_DIR="$gate_bin" \
	"$gate_repo/install.sh" --cli-only --delivers none 2>"$scratch/missing-full"; then
	printf '%s\n' 'Installer accepted a stale full-verification receipt.' >&2
	exit 1
fi
grep -Fq "Missing full ci verification for $gate_v2" "$scratch/missing-full"
verify_gate_fixture "$gate_v2"

if AOPS_SKIP_INSTALL_GATES=0 XDG_STATE_HOME="$gate_state" XDG_CONFIG_HOME="$gate_cfg" \
	XDG_DATA_HOME="$gate_data" AGENT_RUNS_BIN_DIR="$gate_bin" \
	"$gate_repo/install.sh" --cli-only --delivers none; then
	printf '%s\n' 'Installer did not fail on post-install live check failure.' >&2
	exit 1
fi
[[ $(readlink -- "$gate_bin/agent-ops") == "$gate_data/agent-practices/host-providers/agent-practice-ops/$gate_v1/plugin/scripts/agent-ops" ]]
XDG_STATE_HOME="$gate_state" "$root/plugin/scripts/agent-ops" brief list --division agent-practice --json |
	jq -e '[.. | objects | select(.severity? == "blocker" and ((.title? // "") | contains("rolled back")))] | length >= 1' >/dev/null
