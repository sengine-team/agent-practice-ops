#!/usr/bin/env bash
set -euo pipefail

usage() {
	printf '%s\n' 'Usage: ./install.sh [--host auto|all|claude|codex|grok|agy|none|CSV] [--revision REV] [--systemd] [--dashboard-service] [--cleanup-timer] [--garden-escalate-timer] [--desk-sleep-timer] [--maintenance-timer] [--dry-run] [--uninstall] [--skip-cli] [--cli-only]' '       ./install.sh HOST [REVISION] | systemd (deprecated)'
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
	if ((refresh_only)); then
		exec {refresh_lock}<"$providers"
		flock "$refresh_lock"
	fi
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

copy_dashboard_service() {
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local snapshot source temporary
	snapshot=$(timer_snapshot dashboard)
	source="$snapshot/plugin/systemd/agent-ops-dashboard.service"
	[[ -f $source && ! -L $source ]] || die "Missing unit $source."
	mkdir -p -- "$units"
	temporary=$(mktemp "$units/.agent-ops-dashboard.XXXXXXXX")
	if ! install -m 644 -- "$source" "$temporary" ||
		! chmod 644 -- "$temporary" ||
		! mv -fT -- "$temporary" "$units/agent-ops-dashboard.service"; then
		rm -f -- "$temporary"
		die 'Could not copy the dashboard service.'
	fi
	systemctl --user daemon-reload
	printf 'Copied Agent Ops dashboard service for commit %s. Enable the service separately.\n' "${snapshot##*/}"
}

timer_snapshot() {
	local label=$1 installed snapshot
	[[ -L $command_link && -x $command_link ]] ||
		die "Install Agent Ops before linking $label units. Check $command_link."
	installed=$(readlink -- "$command_link")
	snapshot=${installed%/plugin/scripts/agent-ops}
	if [[ $installed != "$snapshot/plugin/scripts/agent-ops" || -L $snapshot ]] ||
		! managed_snapshot "$snapshot"; then
		die "The command link at $command_link must point to an installed Agent Ops snapshot."
	fi
	printf '%s\n' "$snapshot"
}

link_timer_units() {
	local label=$1 service=$2 timer=$3
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local snapshot unit target
	snapshot=$(timer_snapshot "$label")
	mkdir -p -- "$units"
	for unit in "$service" "$timer"; do
		target="$snapshot/plugin/systemd/$unit"
		[[ -f $target && ! -L $target ]] || die "Missing unit $target."
		ln -sfnT -- "$target" "$units/$unit"
	done
	systemctl --user daemon-reload
	printf 'Linked Agent Ops %s units for commit %s. Enable the timer separately.\n' "$label" "${snapshot##*/}"
}

resolve_unit_link() {
	local link=$1 previous
	previous=$(readlink -- "$link")
	if [[ $previous != /* ]]; then
		previous=$(realpath -ms -- "${link%/*}/$previous")
	fi
	printf '%s\n' "$previous"
}

managed_timer_unit() {
	local target=$1 unit=$2 snapshot
	[[ ${target##*/} == "$unit" ]] || return 1
	snapshot=${target%/plugin/systemd/"$unit"}
	[[ $target == "$snapshot/plugin/systemd/$unit" ]] || return 1
	managed_snapshot "$snapshot"
}

unlink_timer_units() {
	local label=$1 service=$2 timer=$3
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local unit link previous wants local_timer
	local_timer="$units/$timer"
	wants="$units/timers.target.wants/$timer"
	if [[ -L $wants ]]; then
		previous=$(resolve_unit_link "$wants")
		if [[ $previous == "$local_timer" && -L $local_timer ]] &&
			managed_timer_unit "$(resolve_unit_link "$local_timer")" "$timer"; then
			rm -- "$wants"
		elif managed_timer_unit "$previous" "$timer"; then
			rm -- "$wants"
		fi
	fi
	for unit in "$service" "$timer"; do
		link="$units/$unit"
		[[ -L $link ]] || continue
		previous=$(resolve_unit_link "$link")
		managed_timer_unit "$previous" "$unit" || continue
		rm -- "$link"
	done
	systemctl --user daemon-reload
	printf 'Unlinked Agent Ops %s units.\n' "$label"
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

prune_providers() {
	local history="$providers/.install-revisions"
	local last='' rollback='' candidate id path status newest='' units
	local config_home
	local -a configs=(
		"$HOME/.claude.json" "$HOME/.codex/config.toml" "${CODEX_HOME:-$HOME/.codex}/config.toml"
		"$HOME/.gemini/config/import_manifest.json" "$HOME/.gemini/config/config.json"
		"$HOME/.gemini/config/hooks.json" "$HOME/.gemini/antigravity-cli/settings.json"
	)
	local -a candidates=("$providers"/*) discard=()
	local -A keep=(["$revision"]=1)

	for config_home in "$HOME/.claude" "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"; do
		configs+=("$config_home/plugins/known_marketplaces.json" "$config_home/plugins/installed_plugins.json"
			"$config_home/settings.json" "$config_home/.claude.json")
	done
	for config_home in "$HOME/.grok" "${GROK_HOME:-$HOME/.grok}"; do
		configs+=("$config_home/installed-plugins/registry.json" "$config_home/plugins.json"
			"$config_home/config.toml" "$config_home/hooks/agent-ops-gate.json")
	done

	if [[ -e $history || -L $history ]]; then
		[[ -f $history && ! -L $history ]] || die "Invalid provider install history at $history."
		read -r last rollback <"$history"
		[[ $last =~ ^[0-9a-f]{40}$ && (-z $rollback || $rollback =~ ^[0-9a-f]{40}$) ]] ||
			die "Invalid provider install history at $history."
		if [[ $last != "$revision" ]]; then rollback=$last; fi
	else
		# Bootstrap rollback from the old command link or the newest other snapshot.
		path=${previous%/plugin/scripts/agent-ops}
		if [[ $path != "$snapshot" && -d $path && ! -L $path ]] && managed_snapshot "$path"; then
			rollback=${path##*/}
		else
			for candidate in "${candidates[@]}"; do
				[[ -d $candidate && ! -L $candidate && $candidate != "$snapshot" ]] || continue
				managed_snapshot "$candidate" || continue
				if [[ $candidate -nt $newest ]]; then newest=$candidate; fi
			done
			rollback=${newest##*/}
		fi
	fi
	if [[ -n $rollback ]]; then keep["$rollback"]=1; fi

	: >"$stage/unit-links"
	for units in "$HOME/.config/systemd/user" "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"; do
		if [[ -d $units ]]; then find -H "$units" -type l -print0 >>"$stage/unit-links"; fi
	done
	for path in "$command_link" "$HOME/.local/bin/agent-ops" "$HOME/.gemini/config/plugins/agent-ops"; do
		if [[ -L $path ]]; then printf '%s\0' "$path" >>"$stage/unit-links"; fi
	done
	while IFS= read -r -d '' path; do
		path=$(realpath -m -- "$path")
		[[ $path == "$providers/"* ]] || continue
		path=${path#"$providers/"}
		path=${path#agy/}
		id=${path%%/*}
		if [[ $id =~ ^[0-9a-f]{40}$ ]]; then keep["$id"]=1; fi
	done <"$stage/unit-links"
	for path in "$command_link" "$HOME/.local/bin/agent-ops"; do
		if [[ -f $path && ! -L $path ]]; then configs+=("$path"); fi
	done

	if [[ ! -L $providers/agy ]]; then candidates+=("$providers/agy"/*); fi
	for candidate in "${candidates[@]}"; do
		id=${candidate##*/}
		[[ $id =~ ^[0-9a-f]{40}$ && -d $candidate && ! -L $candidate ]] || continue
		[[ ! ${keep[$id]+yes} ]] || continue
		# Match the revision as text so escaping in host configs cannot hide the path.
		for path in "${configs[@]}"; do
			[[ -e $path || -L $path ]] || continue
			[[ -f $path ]] || die "Cannot inspect provider references in $path."
			if grep -aF -- "$id" "$path" >/dev/null; then continue 2; else status=$?; fi
			((status == 1)) || die "Cannot inspect provider references in $path."
		done
		discard+=("$candidate")
	done

	printf '%s %s\n' "$revision" "$rollback" >"$stage/install-revisions"
	mv -T -- "$stage/install-revisions" "$history"
	for candidate in "${discard[@]}"; do
		rm -rf --one-file-system -- "$candidate"
		printf 'Pruned Agent Ops provider directory %s.\n' "$candidate"
	done
}

bad_args() {
	usage >&2
	exit 2
}

requests=()
hosts=()
known=(claude codex grok agy)
rev=HEAD
dry=0
remove=0
cli=1
systemd=0
dashboard_service=0
cleanup_timer=0
garden_escalate_timer=0
desk_sleep_timer=0
maintenance_timer=0
while (($#)); do
	case $1 in
	-h | --help)
		usage
		exit 0
		;;
	--dry-run) dry=1 ;;
	--uninstall) remove=1 ;;
	--skip-cli) cli=0 ;;
	--systemd | systemd) systemd=1 ;;
	--dashboard-service) dashboard_service=1 ;;
	--cleanup-timer) cleanup_timer=1 ;;
	--garden-escalate-timer) garden_escalate_timer=1 ;;
	--desk-sleep-timer) desk_sleep_timer=1 ;;
	--maintenance-timer) maintenance_timer=1 ;;
	--cli-only) requests+=(none) ;;
	--host)
		[[ ${2-} && $2 != ,* && $2 != *, && $2 != *,,* ]] || bad_args
		IFS=, read -ra subset <<<"$2"
		requests+=("${subset[@]}")
		shift
		;;
	--revision)
		[[ ${2-} && $2 != -* ]] || bad_args
		rev=$2
		shift
		;;
	claude | codex | grok | agy)
		requests+=("$1")
		if [[ $1 == codex && ${2-} && $2 != -* ]]; then
			rev=$2
			shift
		fi
		;;
	*) bad_args ;;
	esac
	shift
done
if (((systemd || dashboard_service) && remove)); then bad_args; fi
refresh_only=0
if ((${#requests[@]} == 0)); then
	if ((systemd || dashboard_service || cleanup_timer || garden_escalate_timer || desk_sleep_timer || maintenance_timer)) && [[ $rev == HEAD ]]; then refresh_only=1; else requests+=(auto); fi
fi
for request in "${requests[@]}"; do
	case $request in
	auto | none | all) ((${#requests[@]} == 1)) || bad_args ;;
	claude | codex | grok | agy) ;;
	*) bad_args ;;
	esac
done
for host in "${known[@]}"; do
	case " ${requests[*]} " in
	*" $host "* | ' all ') command -v "$host" >/dev/null || die "Install $host and make it available on PATH." ;;
	' auto ') if ! command -v "$host" >/dev/null; then
		printf 'Skipping missing %s.\n' "$host"
		continue
	fi ;;
	*) continue ;;
	esac
	hosts+=("$host")
done
if ((systemd || dashboard_service || cleanup_timer || garden_escalate_timer || desk_sleep_timer || maintenance_timer)); then command -v systemctl >/dev/null || die 'Missing systemctl.'; fi

providers=$(realpath -m -- "${XDG_DATA_HOME:-$HOME/.local/share}/agent-practices/host-providers/agent-practice-ops")
bin_dir="${AGENT_RUNS_BIN_DIR:-$HOME/.local/bin}"
command_link="$bin_dir/agent-ops"
if ((refresh_only)); then
	if ((dry)); then
		if ((systemd)); then echo 'Would refresh installed Agent Ops systemd links.'; fi
		if ((dashboard_service)); then echo 'Would copy the Agent Ops dashboard service without enabling it.'; fi
		if ((cleanup_timer && remove)); then
			echo 'Would unlink Agent Ops cleanup units.'
		elif ((cleanup_timer)); then
			echo 'Would link Agent Ops cleanup units without enabling the timer.'
		fi
		if ((garden_escalate_timer && remove)); then
			echo 'Would unlink Agent Ops garden escalation units.'
		elif ((garden_escalate_timer)); then
			echo 'Would link Agent Ops garden escalation units without enabling the timer.'
		fi
		if ((desk_sleep_timer && remove)); then
			echo 'Would unlink Agent Ops desk sleep units.'
		elif ((desk_sleep_timer)); then
			echo 'Would link Agent Ops desk sleep units without enabling the timer.'
		fi
		if ((maintenance_timer && remove)); then
			echo 'Would unlink Agent Ops maintenance units.'
		elif ((maintenance_timer)); then
			echo 'Would link Agent Ops maintenance units without enabling the timer.'
		fi
	else
		if ((systemd)); then refresh_systemd; fi
		if ((dashboard_service)); then copy_dashboard_service; fi
		if ((cleanup_timer && remove)); then
			unlink_timer_units cleanup agent-ops-cleanup.service agent-ops-cleanup.timer
		elif ((cleanup_timer)); then
			link_timer_units cleanup agent-ops-cleanup.service agent-ops-cleanup.timer
		fi
		if ((garden_escalate_timer && remove)); then
			unlink_timer_units 'garden escalation' agent-garden-escalate.service agent-garden-escalate.timer
		elif ((garden_escalate_timer)); then
			link_timer_units 'garden escalation' agent-garden-escalate.service agent-garden-escalate.timer
		fi
		if ((desk_sleep_timer && remove)); then
			unlink_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
		elif ((desk_sleep_timer)); then
			link_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
		fi
		if ((maintenance_timer && remove)); then
			unlink_timer_units maintenance agent-ops-maintenance.service agent-ops-maintenance.timer
		elif ((maintenance_timer)); then
			link_timer_units maintenance agent-ops-maintenance.service agent-ops-maintenance.timer
		fi
	fi
	exit 0
fi

root=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)
installer_revision=$(git -C "$root" rev-parse HEAD)
revision=$(git -C "$root" rev-parse --verify --end-of-options "$rev^{commit}") || die "Unknown revision $rev."
git -C "$root" cat-file -e "$installer_revision:install.sh" ||
	die 'Commit the installer before installing.'

snapshot="$providers/$revision"
target="$snapshot/plugin/scripts/agent-ops"
market=agent-practice-ops-local
selector=agent-ops@$market

claude_host() {
	local path installed
	path=$(claude plugin marketplace list --json | jq -er --arg m "$market" '[.[] | select(.name==$m) | .path][0] // ""')
	installed=$(claude plugin list --json | jq -r --arg id "$selector" 'any(.[]; .id==$id and .scope=="user")')
	if ((remove)); then
		if [[ $installed == true ]]; then claude plugin uninstall "$selector" --scope user; fi
		if [[ -n $path ]]; then claude plugin marketplace remove "$market" --scope user; fi
		return
	fi
	if [[ $path == "$snapshot" ]]; then
		claude plugin marketplace update "$market"
	else
		if [[ -n $path ]]; then claude plugin marketplace remove "$market" --scope user; fi
		claude plugin marketplace add "$snapshot" --scope user
		installed=false
	fi
	if [[ $installed == true ]]; then claude plugin update "$selector" --scope user; else claude plugin install "$selector" --scope user; fi
	claude plugin list --json | jq -e --arg id "$selector" 'any(.[]; .id==$id and .scope=="user" and .enabled)' >/dev/null
}

grok_count() {
	grok plugin list --json | jq -e 'map(select(.name=="agent-ops")) | length'
}

grok_host() {
	local count previous_count
	count=$(grok_count)
	while ((count)); do
		grok plugin uninstall agent-ops
		previous_count=$count
		count=$(grok_count)
		((count < previous_count)) || die 'Grok did not remove its Agent Ops entry.'
	done
	if ((remove)); then
		"$root/plugin/hooks/grok/install_grok_hooks.sh" --uninstall
	else
		grok plugin install "$snapshot/plugin" --trust
		[[ $(grok_count) == 1 ]] || die 'Expected one installed Grok Agent Ops entry.'
		"$snapshot/plugin/hooks/grok/install_grok_hooks.sh"
	fi
}

agy_host() {
	local bundle="$providers/agy/$revision" installed
	if ((remove)); then
		installed=$(agy plugin list --json | jq -r 'any(.[]; .name=="agent-ops")')
		if [[ $installed == true ]]; then agy plugin uninstall agent-ops; fi
		return
	fi
	if [[ ! -d $bundle ]]; then
		cp -a -- "$snapshot/plugin" "$stage/agy"
		rm -- "$stage/agy/hooks/hooks.json"
		agy plugin validate "$stage/agy" --strict
		mkdir -p -- "$providers/agy"
		mv -T -- "$stage/agy" "$bundle"
	else
		agy plugin validate "$bundle" --strict
	fi
	agy plugin install "$bundle"
}

codex_host() {
	local markets name installer installed
	if ((remove)); then
		markets=$(codex plugin marketplace list --json | jq -r '.marketplaces[].name | select(test("^agent-practice-ops-local(-skills)?-[0-9a-f]{64}$") or .=="agent-practice-ops-local")')
		installed=$(codex plugin list --json | jq -r '.installed[].pluginId')
		while IFS= read -r name; do
			[[ -n $name ]] || continue
			if grep -Fxq -- "agent-ops@$name" <<<"$installed"; then codex plugin remove "agent-ops@$name"; fi
			codex plugin marketplace remove "$name"
		done <<<"$markets"
		return
	fi
	installer="$snapshot"
	if [[ $installer_revision != "$revision" ]]; then
		installer="$stage/installer"
		mkdir -- "$installer"
		git -C "$root" archive "$installer_revision" plugin/scripts | tar -x -C "$installer"
	fi
	python3 -IB - "$snapshot" "$providers" "$installer" "$root" <<'PY' ||
import sys
from pathlib import Path

snapshot, providers, installer, repo = map(Path, sys.argv[1:])
sys.path.insert(0, str(installer / "plugin/scripts"))
from agent_ops.codex_bundle import install
from agent_ops.codex_hook_gate import codex_config_lock

try:
    with codex_config_lock():
        install(snapshot, providers, repo)
except (OSError, RuntimeError, ValueError) as exc:
    sys.exit(f"Cannot install Codex hooks: {exc}")
PY
		die 'Codex hook verification failed. Correct the mismatch and rerun the installer.'
}

herdr_integration_target() {
	case "$1" in
	agy) printf '%s\n' antigravity-cli ;;
	claude | codex | grok) printf '%s\n' "$1" ;;
	*) return 1 ;;
	esac
}

herdr_integration_host() {
	local target
	((! remove)) || return 0
	command -v herdr >/dev/null 2>&1 || return 0
	target=$(herdr_integration_target "$1") || return 0
	herdr integration install "$target"
}

if ((dry)); then
	if ((! remove)); then printf 'Would stage commit %s at %s.\n' "$revision" "$snapshot"; fi
	for host in "${hosts[@]}"; do
		case "$host:$remove" in
		claude:0) printf 'Would add or update the Claude marketplace at %s and install or update %s.\n' "$snapshot" "$selector" ;;
		codex:0) echo 'Would register the Codex hook and skill bundles and verify hook trust.' ;;
		grok:0) printf 'Would remove prior Grok agent-ops entries, run grok plugin install %q --trust and install global hooks.\n' "$snapshot/plugin" ;;
		agy:0) printf 'Would run agy plugin validate --strict and agy plugin install for %s.\n' "$providers/agy/$revision" ;;
		*:1) printf 'Would remove the managed %s registrations for agent-ops.\n' "$host" ;;
		esac
		if ((! remove)) && command -v herdr >/dev/null 2>&1 &&
			herdr_target=$(herdr_integration_target "$host"); then
			printf 'Would run herdr integration install %s.\n' "$herdr_target"
		fi
	done
	if ((cli)); then
		if ((remove)); then
			printf 'Would unlink %s if managed.\n' "$command_link"
		else printf 'Would link %s to %s.\n' "$command_link" "$target"; fi
	fi
	if ((systemd)); then echo 'Would refresh installed systemd links.'; fi
	if ((dashboard_service)); then echo 'Would copy the Agent Ops dashboard service without enabling it.'; fi
	if ((cleanup_timer && remove)); then
		echo 'Would unlink Agent Ops cleanup units.'
	elif ((cleanup_timer)); then
		echo 'Would link Agent Ops cleanup units without enabling the timer.'
	fi
	if ((garden_escalate_timer && remove)); then
		echo 'Would unlink Agent Ops garden escalation units.'
	elif ((garden_escalate_timer)); then
		echo 'Would link Agent Ops garden escalation units without enabling the timer.'
	fi
	if ((desk_sleep_timer && remove)); then
		echo 'Would unlink Agent Ops desk sleep units.'
	elif ((desk_sleep_timer)); then
		echo 'Would link Agent Ops desk sleep units without enabling the timer.'
	fi
	if ((maintenance_timer && remove)); then
		echo 'Would unlink Agent Ops maintenance units.'
	elif ((maintenance_timer)); then
		echo 'Would link Agent Ops maintenance units without enabling the timer.'
	fi
	exit 0
fi
mkdir -p -- "$providers"
exec {install_lock}<"$providers"
flock "$install_lock"
previous=
if [[ -L $command_link ]]; then previous=$(readlink -- "$command_link"); fi
if ((cli && ! remove)) && [[ -e $command_link || -L $command_link ]]; then
	if [[ $previous != */plugin/scripts/agent-ops ]] || ! managed_snapshot "${previous%/plugin/scripts/agent-ops}"; then
		die "Move the existing $command_link aside before installing this revision."
	fi
fi
if ((! remove)); then
	stage=$(mktemp -d "$providers/.staging.XXXXXXXX")
	trap 'rm -rf -- "$stage"' EXIT
	mkdir -m 755 -- "$stage/source"
	git -C "$root" archive "$revision" .claude-plugin .agents/plugins plugin | tar -x -C "$stage/source"
	if [[ -e $snapshot || -L $snapshot ]]; then
		verify_snapshot
	else
		mv -T -- "$stage/source" "$snapshot"
	fi
	[[ -x $target ]] || die "Incomplete snapshot at $snapshot."
fi
for host in "${hosts[@]}"; do
	"${host}_host"
	herdr_integration_host "$host"
done
if ((cleanup_timer && remove)); then
	unlink_timer_units cleanup agent-ops-cleanup.service agent-ops-cleanup.timer
fi
if ((garden_escalate_timer && remove)); then
	unlink_timer_units 'garden escalation' agent-garden-escalate.service agent-garden-escalate.timer
fi
if ((desk_sleep_timer && remove)); then
	unlink_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
fi
if ((maintenance_timer && remove)); then
	unlink_timer_units maintenance agent-ops-maintenance.service agent-ops-maintenance.timer
fi
if ((cli)); then
	if ((remove)); then
		if [[ $previous == */plugin/scripts/agent-ops ]] && managed_snapshot "${previous%/plugin/scripts/agent-ops}"; then rm -- "$command_link"; fi
	elif [[ $previous != "$target" ]]; then
		mkdir -p -- "$bin_dir"
		ln -sfnT -- "$target" "$command_link"
	fi
fi
if ((systemd || (! remove && (dashboard_service || cleanup_timer || garden_escalate_timer || desk_sleep_timer || maintenance_timer)))); then
	if ((systemd)); then refresh_systemd; fi
	if ((dashboard_service)); then copy_dashboard_service; fi
	if ((cleanup_timer)); then
		link_timer_units cleanup agent-ops-cleanup.service agent-ops-cleanup.timer
	fi
	if ((garden_escalate_timer)); then
		link_timer_units 'garden escalation' agent-garden-escalate.service agent-garden-escalate.timer
	fi
	if ((desk_sleep_timer)); then
		link_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
	fi
	if ((maintenance_timer)); then
		link_timer_units maintenance agent-ops-maintenance.service agent-ops-maintenance.timer
	fi
fi
if ((! remove)); then prune_providers; fi
