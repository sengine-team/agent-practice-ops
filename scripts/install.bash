#!/usr/bin/env bash
set -euo pipefail

# Offline release input accepts no live installation flags.
if [[ ${1-} == --bundle || ${1-} == --root ]]; then
	if [[ $# != 4 || ! (($1 == --bundle && $3 == --root) || ($1 == --root && $3 == --bundle)) ]]; then
		echo 'Expected --bundle PATH --root NEW_SCRATCH_HOME' >&2
		exit 2
	fi
	bundle=$2
	target=$4
	if [[ $1 == --root ]]; then
		bundle=$4
		target=$2
	fi
	exec python3 -IB - "$(dirname -- "$0")/../plugin/scripts" "$bundle" "$target" <<'PYTHON'
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
from agent_ops.release_bundle import copy_bundle
print(copy_bundle(Path(sys.argv[2]), Path(sys.argv[3])))
PYTHON
fi

usage() {
	printf '%s\n' 'Usage: ./install.sh --bundle PATH --root NEW_SCRATCH_HOME' '       ./install.sh [--host auto|all|claude|codex|grok|agy|none|CSV] [--revision REV] [--delivers PLAN|none] [--systemd] [--dashboard-service] [--cleanup-timer] [--garden-escalate-timer] [--desk-sleep-timer | --enable-desk-sleep | --disable-desk-sleep] [--maintenance-timer] [--sprawl-full-scan-timer] [--dry-run] [--uninstall] [--skip-cli] [--cli-only]' '       ./install.sh HOST [REVISION] | systemd (deprecated)'
}

die() {
	printf 'agent-practice-ops: %s\n' "$*" >&2
	exit 1
}

managed_snapshot() {
	local suffix=${1#"$providers/"}
	[[ "$1" == "$providers/"* && "$suffix" =~ ^[0-9a-f]{40}$ ]]
}

# Stock macOS has neither GNU realpath -m and -s nor mv -T, so Python stands in there.
# Only tools that answer --version (GNU and compatible) take those options. Choose by
# that, not by failure, so a real error from them still stops the installer.
gnu_tool() {
	"$1" --version >/dev/null 2>&1
}

# Resolve symlinks in a path that may not exist yet.
real_path() {
	if gnu_tool realpath; then
		realpath -m -- "$1"
	else
		python3 -IB -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
	fi
}

# Make a path absolute and drop its dot segments, without following symlinks.
plain_path() {
	if gnu_tool realpath; then
		realpath -ms -- "$1"
	else
		python3 -IB -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "$1"
	fi
}

# Rename over the destination itself, never into a directory it names.
rename_over() {
	if gnu_tool mv; then
		mv -fT -- "$1" "$2"
	else
		python3 -IB -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$1" "$2"
	fi
}

# Point a symlink at a target, replacing the link itself, never writing inside a directory it names.
link_over() {
	if gnu_tool ln; then
		ln -sfnT -- "$1" "$2"
	else
		python3 -IB -c 'import os, sys; t = f"{sys.argv[2]}.{os.getpid()}"; os.symlink(sys.argv[1], t); os.replace(t, sys.argv[2])' "$1" "$2"
	fi
}

copy_unit_file() {
	local source=$1 dest=$2 temporary
	[[ -f $source && ! -L $source ]] || die "Missing unit $source."
	temporary=$(mktemp "${dest%/*}/.${dest##*/}.XXXXXXXX")
	if ! install -m 644 -- "$source" "$temporary" ||
		! chmod 644 "$temporary" ||
		! rename_over "$temporary" "$dest"; then
		rm -f -- "$temporary"
		die "Could not copy ${dest##*/}."
	fi
}

manage_desk_timer() {
	local timer=agent-ops-desk-sleep.timer service=agent-ops-desk-sleep.service
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user" unit snapshot expected
	[[ -n $desk_control ]] || return 0
	if ((dry)); then
		printf 'Would %s and verify %s.\n' "$desk_control" "$timer"
		return 0
	fi
	snapshot=$(timer_snapshot 'desk sleep')
	for unit in "$timer" "$service"; do
		if [[ -L $units/$unit ]]; then
			managed_timer_unit "$(resolve_unit_link "$units/$unit")" "$unit" || die "Unmanaged $unit."
		elif [[ -e $units/$unit ]]; then
			managed_copied_unit "$units/$unit" "$unit" || die "Unmanaged $unit."
		fi
	done
	if [[ $desk_control == disable-desk-sleep ]]; then
		mkdir -p -- "$units"
		touch -- "$desk_disabled"
		systemctl --user disable --now "$timer"
		expected=disabled
	else
		copy_timer_units 'desk sleep' "$service" "$timer"
		local was_disabled=0
		if [[ -e $desk_disabled ]]; then
			was_disabled=1
			rm -- "$desk_disabled"
		fi
		if ! systemctl --user enable --now "$timer"; then
			if ((was_disabled)); then touch -- "$desk_disabled"; fi
			die 'Could not enable and start the desk sleep timer.'
		fi
		expected=enabled
	fi
	local enabled active
	enabled=$(systemctl --user is-enabled "$timer") || :
	active=$(systemctl --user is-active "$timer") || :
	[[ $enabled == "$expected" ]] || die "Unexpected desk sleep enablement: $enabled."
	if [[ $expected == enabled ]]; then
		[[ $active == active ]] || die "Desk sleep timer is $active."
		for unit in "$timer" "$service"; do
			[[ $(systemctl --user show "$unit" -p FragmentPath --value) == "$units/$unit" ]] ||
				die "Unexpected $unit source."
			cmp -s -- "$snapshot/plugin/systemd/$unit" "$units/$unit" || die "Stale $unit."
		done
		python3 -IB - "$(hostname)" "${snapshot##*/}" <<'PYTHON'
import json, sys
print(json.dumps(dict(host=sys.argv[1], revision=sys.argv[2],
                      checks=dict(desk_sleep_enabled=True, desk_sleep_active=True, desk_sleep_units=True))))
PYTHON
	else
		[[ $active == inactive ]] || die "Desk sleep timer is $active."
	fi
	printf 'Desk sleep %s %s for %s.\n' "$enabled" "$active" "${snapshot##*/}"
}

daily_cleanup=agent-ops-cleanup.timer
cleanup_timers=(agent-ops-light-clean.timer agent-ops-deep-clean.timer)
cleanup_units=("${cleanup_timers[@]}" agent-ops-light-clean.service agent-ops-deep-clean.service)

cleanup_property() {
	systemctl --user show "$1" -p "$2" --value
}

cleanup_idle() {
	local state
	state=$(cleanup_property "$1" ActiveState) || return
	[[ $state == inactive || $state == failed ]]
}

retire_daily_cleanup() {
	local units=$1 timer="$1/$daily_cleanup" record="$1/.agent-ops-daily-cleanup-state"
	local fragment active enabled link_target='' load_state captured=0
	if [[ -L $timer ]]; then link_target=$(readlink -- "$timer"); fi
	if [[ ! -f $record ]]; then
		fragment=$(cleanup_property "$daily_cleanup" FragmentPath)
		load_state=$(cleanup_property "$daily_cleanup" LoadState)
		if [[ -z $fragment && ! -e $timer && ! -L $timer ]] ||
			[[ $link_target == /dev/null && $load_state == masked ]]; then
			if ! cleanup_idle "$daily_cleanup" || ! cleanup_idle agent-ops-cleanup.service; then
				die 'Daily cleanup is running. Retry after it finishes.'
			fi
			return 0
		fi
		[[ $fragment == "$timer" ]] || die "Unexpected daily cleanup timer location: $fragment."
		[[ -f $timer ]] || die "Missing daily cleanup timer at $timer."
		active=$(cleanup_property "$daily_cleanup" ActiveState)
		enabled=$(cleanup_property "$daily_cleanup" UnitFileState)
		[[ $active == active || $active == inactive || $active == failed ]] ||
			die "Daily cleanup timer is $active. Retry when stable."
		cleanup_idle agent-ops-cleanup.service || die 'Daily cleanup is running. Retry after it finishes.'
		# Keep relative symlinks valid and retain their provider during pruning.
		[[ ! -d $timer.previous ]] || die "Invalid daily cleanup backup at $timer.previous."
		cp -pP -- "$timer" "$timer.previous"
		local receipt
		receipt=$(mktemp "$units/.agent-ops-daily-cleanup-state.XXXXXXXX")
		printf '%s %s\n' "$active" "$enabled" >"$receipt"
		rename_over "$receipt" "$record"
		captured=1
	fi
	[[ -f $timer.previous && ! -L $record ]] || die 'Missing daily cleanup rollback state.'
	load_state=$(cleanup_property "$daily_cleanup" LoadState)
	if [[ $link_target != /dev/null ]]; then
		read -r active enabled <"$record"
		if ! cleanup_idle agent-ops-cleanup.service; then
			if ((captured)); then rm -- "$record" "$timer.previous"; fi
			die 'Daily cleanup is running. Retry after it finishes.'
		fi
		systemctl --user stop "$daily_cleanup"
		if ! cleanup_idle agent-ops-cleanup.service; then
			if [[ $active == active ]]; then systemctl --user start "$daily_cleanup"; fi
			if ((captured)); then rm -- "$record" "$timer.previous"; fi
			die 'Daily cleanup started during migration. Retry after it finishes.'
		fi
		link_over /dev/null "$timer"
		systemctl --user daemon-reload
	elif [[ $load_state != masked ]]; then
		systemctl --user daemon-reload
	fi
	load_state=$(cleanup_property "$daily_cleanup" LoadState)
	[[ $load_state == masked ]] ||
		die 'Daily cleanup mask is not loaded. Reload the user manager and retry.'
	if ! cleanup_idle "$daily_cleanup" || ! cleanup_idle agent-ops-cleanup.service; then
		die 'Daily cleanup has not stopped. Retry after it finishes.'
	fi
}

start_cleanup_timers() {
	local units=$1 record="$1/.agent-ops-daily-cleanup-state" active='' enabled=''
	local workshop=agent-ops-workshop.target fragment workshop_state
	if [[ -f $record ]]; then
		read -r active enabled <"$record"
		if [[ $enabled == enabled ]]; then
			systemctl --user enable "${cleanup_timers[@]}"
		elif [[ $enabled == enabled-runtime ]]; then
			systemctl --user enable --runtime "${cleanup_timers[@]}"
		fi
	fi
	fragment=$(cleanup_property "$workshop" FragmentPath)
	workshop_state=$(cleanup_property "$workshop" ActiveState)
	if [[ $active == active || ($fragment == "$units/$workshop" && $workshop_state == active) ]]; then
		systemctl --user start "${cleanup_timers[@]}"
	fi
}

remove_cleanup_timers() {
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local timer="$units/$daily_cleanup" record="$units/.agent-ops-daily-cleanup-state"
	local unit active enabled='' fragment timer_target='' saved_target
	local -a managed=() stopped=() disable_options=()
	if [[ -f $record ]]; then
		[[ -f $timer.previous && ! -L $record ]] || die 'Missing daily cleanup rollback state.'
		read -r active enabled <"$record"
		if [[ $enabled == enabled-runtime ]]; then disable_options+=(--runtime); fi
	fi
	for unit in "${cleanup_units[@]}"; do
		[[ -e $units/$unit || -L $units/$unit ]] || continue
		managed_copied_unit "$units/$unit" "$unit" || die "Refusing to remove locally managed $unit."
		fragment=$(cleanup_property "$unit" FragmentPath)
		[[ $fragment == "$units/$unit" ]] ||
			die "Unexpected $unit location."
		managed+=("$unit")
		if [[ $unit == *.timer ]]; then stopped+=("$unit"); fi
	done
	if ((${#stopped[@]})); then
		for unit in "${managed[@]}"; do
			[[ $unit == *.timer ]] || cleanup_idle "$unit" || die "$unit is running. Retry after it finishes."
		done
		systemctl --user stop "${stopped[@]}"
		for unit in "${managed[@]}"; do
			cleanup_idle "$unit" || die "$unit has not stopped. Retry after it finishes."
		done
		systemctl --user disable "${disable_options[@]}" "${stopped[@]}"
	fi
	for unit in "${managed[@]}"; do rm -- "$units/$unit"; done
	if ((${#managed[@]})); then systemctl --user daemon-reload; fi
	if [[ -f $record ]]; then
		for unit in "${cleanup_units[@]}"; do
			cleanup_idle "$unit" || die "$unit has not stopped. Retry after it finishes."
		done
		if [[ -L $timer ]]; then timer_target=$(readlink -- "$timer"); fi
		if [[ $timer_target == /dev/null ]]; then
			if [[ -L $timer.previous ]]; then
				saved_target=$(readlink -- "$timer.previous")
				link_over "$saved_target" "$timer"
			else
				local restore
				restore=$(mktemp "$units/.agent-ops-daily-cleanup-restore.XXXXXXXX")
				cp -p -- "$timer.previous" "$restore"
				rename_over "$restore" "$timer"
			fi
		elif ! cmp -s -- "$timer.previous" "$timer"; then
			die 'Daily cleanup rollback state does not match the installed timer.'
		fi
		systemctl --user daemon-reload
		if [[ $active == active ]]; then systemctl --user start "$daily_cleanup"; fi
		rm -- "$record" "$timer.previous"
	fi
}

refresh_systemd() {
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local refresh_lock installed snapshot directory link previous unit old target index two_tier=0
	local -a candidates=("$units"/*) links=() targets=() copy_sources=() copy_dests=()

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

	# A registered build is sampled by a sibling service on the existing tick.
	unit=agent-ops-build-progress.service
	target="$snapshot/plugin/systemd/$unit"
	if [[ -f $target && ! -L $target ]]; then
		mkdir -p -- "$units"
		if [[ -e $units/$unit || -L $units/$unit ]]; then
			managed_copied_unit "$units/$unit" "$unit" || die "Refusing to replace locally managed $unit."
		fi
		if ! cmp -s -- "$target" "$units/$unit"; then
			copy_sources+=("$target")
			copy_dests+=("$units/$unit")
		fi
	fi

	local -a workshop_cleanup=()
	if [[ -f $snapshot/plugin/systemd/agent-ops-light-clean.timer ]]; then
		two_tier=1
		workshop_cleanup=("${cleanup_units[@]}")
	fi
	if [[ -f $snapshot/plugin/systemd/agent-ops-workshop.target ]]; then
		for unit in agent-ops-workshop.target agent-ops-workshop-health.service agent-ops-workshop-health.timer \
			agent-ops-reap-panes.timer.d/workshop-target.conf "${workshop_cleanup[@]}"; do
			target="$snapshot/plugin/systemd/$unit"
			[[ -f $target && ! -L $target ]] || die "Missing unit $target."
			link="$units/$unit"
			[[ ! -L ${link%/*} ]] || die "Refusing to copy through symlink ${link%/*}."
			if [[ -e $link || -L $link ]]; then
				managed_copied_unit "$link" "$unit" || die "Refusing to replace locally managed $unit."
			fi
			if ! cmp -s -- "$target" "$link"; then
				copy_sources+=("$target")
				copy_dests+=("$link")
			fi
		done
	fi

	for directory in "$units"/*.wants "$units"/*.requires "$units"/*.upholds; do
		[[ -d $directory && ! -L $directory ]] || continue
		candidates+=("$directory"/*)
	done
	for link in "${candidates[@]}"; do
		[[ -L $link ]] || continue
		previous=$(readlink -- "$link")
		if [[ $previous != /* ]]; then
			previous=$(plain_path "${link%/*}/$previous")
		fi
		unit=${previous##*/}
		if { ((two_tier)) || [[ -f $units/.agent-ops-daily-cleanup-state ]]; } &&
			[[ $unit == agent-ops-cleanup.timer || $unit == agent-ops-cleanup.service ]]; then continue; fi
		old=${previous%/plugin/systemd/*}
		[[ $previous == "$old/plugin/systemd/$unit" ]] || continue
		managed_snapshot "$old" || continue
		target="$snapshot/plugin/systemd/$unit"
		if [[ ! -f $target || -L $target ]]; then
			((! systemd)) || die "Missing unit $target for $link."
			# Implicit refresh leaves links for units this version dropped.
			printf 'Warning: %s has no unit for %s. Remove that link.\n' "${snapshot##*/}" "$link" >&2
			continue
		fi
		if [[ $link == "$units/agent-garden.service" ]]; then
			copy_sources+=("$target")
			copy_dests+=("$link")
			continue
		fi
		[[ $previous != "$target" ]] || continue
		links+=("$link")
		targets+=("$target")
	done
	for unit in agent-garden.service agent-sprawl-full-scan.service agent-sprawl-full-scan.timer; do
		if [[ -f $units/$unit && ! -L $units/$unit ]]; then
			target="$snapshot/plugin/systemd/$unit"
			[[ -f $target && ! -L $target ]] || die "Missing unit $target for $units/$unit."
			if ! cmp -s -- "$target" "$units/$unit"; then
				copy_sources+=("$target")
				copy_dests+=("$units/$unit")
			fi
		fi
	done

	for unit in agent-ops-dashboard.service agent-ops-tick.timer agent-ops-desk-sleep.timer agent-ops-cleanup.timer; do
		link="$units/$unit"
		target="$snapshot/plugin/systemd/$unit"
		if [[ $unit == "$daily_cleanup" && ($two_tier == 1 || -f $units/.agent-ops-daily-cleanup-state) ]]; then continue; fi
		if [[ -f $target && ! -L $target ]] && ! cmp -s -- "$target" "$link" &&
			managed_copied_unit "$link" "$unit"; then
			copy_sources+=("$target")
			copy_dests+=("$link")
		fi
	done

	if ((two_tier)); then
		retire_daily_cleanup "$units"
	elif [[ -f $units/.agent-ops-daily-cleanup-state || -e $units/agent-ops-light-clean.timer ]]; then
		remove_cleanup_timers
	fi
	for index in "${!links[@]}"; do
		link_over "${targets[index]}" "${links[index]}"
	done
	for index in "${!copy_dests[@]}"; do
		mkdir -p -- "$(dirname -- "${copy_dests[index]}")"
		copy_unit_file "${copy_sources[index]}" "${copy_dests[index]}"
	done
	systemctl --user daemon-reload
	if ((two_tier)); then start_cleanup_timers "$units"; fi
	printf 'Refreshed %s Agent Ops systemd links for commit %s.\n' "${#links[@]}" "${snapshot##*/}"
}

# Units linked by an earlier install follow the command to its new snapshot.
# A running dashboard keeps its old code in memory, so it restarts.
follow_installed_units() {
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user" link previous
	command -v systemctl >/dev/null || return 0
	if ((! systemd)); then
		for link in "$units"/*; do
			if [[ -L $link ]]; then
				previous=$(readlink -- "$link")
				[[ $previous == "$providers"/*/plugin/systemd/* ]] || continue
			else
				case ${link##*/} in
				agent-sprawl-full-scan.* | agent-ops-workshop.target) ;;
				agent-ops-dashboard.service | agent-ops-tick.timer | agent-ops-desk-sleep.timer | agent-ops-cleanup.timer)
					managed_copied_unit "$link" "${link##*/}" || continue
					;;
				*) continue ;;
				esac
			fi
			refresh_systemd
			break
		done
	fi
	# A scratch install shares the real user manager, so check whose unit it is.
	link="$units/agent-ops-dashboard.service"
	if [[ -f $link && $(systemctl --user show agent-ops-dashboard.service -p FragmentPath --value) == "$link" ]] &&
		systemctl --user is-active --quiet agent-ops-dashboard.service; then
		systemctl --user restart agent-ops-dashboard.service
		printf 'Restarted the Agent Ops dashboard.\n'
	fi
}

copy_dashboard_service() {
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local snapshot source
	snapshot=$(timer_snapshot dashboard)
	source="$snapshot/plugin/systemd/agent-ops-dashboard.service"
	mkdir -p -- "$units"
	copy_unit_file "$source" "$units/agent-ops-dashboard.service"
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

copy_timer_units() {
	local label=$1 service=$2 timer=$3
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local snapshot unit source
	snapshot=$(timer_snapshot "$label")
	mkdir -p -- "$units"
	for unit in "$service" "$timer"; do
		source="$snapshot/plugin/systemd/$unit"
		copy_unit_file "$source" "$units/$unit"
	done
	systemctl --user daemon-reload
	printf 'Copied Agent Ops %s units for commit %s.\n' "$label" "${snapshot##*/}"
}

managed_copied_unit() {
	local file=$1 unit=$2 candidate source
	[[ -f $file && ! -L $file ]] || return 1
	for candidate in "$providers"/*; do
		[[ -d $candidate && ! -L $candidate ]] || continue
		managed_snapshot "$candidate" || continue
		source="$candidate/plugin/systemd/$unit"
		[[ -f $source && ! -L $source ]] || continue
		if cmp -s -- "$source" "$file"; then
			return 0
		fi
	done
	return 1
}

remove_copied_timer_units() {
	local label=$1 service=$2 timer=$3
	local units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
	local unit file previous wants local_timer
	local_timer="$units/$timer"
	wants="$units/timers.target.wants/$timer"
	if [[ -L $wants ]]; then
		previous=$(resolve_unit_link "$wants")
		if [[ $previous == "$local_timer" ]] && managed_copied_unit "$local_timer" "$timer"; then
			rm -- "$wants"
		elif managed_timer_unit "$previous" "$timer"; then
			rm -- "$wants"
		fi
	fi
	for unit in "$service" "$timer"; do
		file="$units/$unit"
		managed_copied_unit "$file" "$unit" || continue
		rm -- "$file"
	done
	systemctl --user daemon-reload
	printf 'Removed Agent Ops %s units.\n' "$label"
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
		link_over "$target" "$units/$unit"
	done
	systemctl --user daemon-reload
	printf 'Linked Agent Ops %s units for commit %s. Enable the timer separately.\n' "$label" "${snapshot##*/}"
}

resolve_unit_link() {
	local link=$1 previous
	previous=$(readlink -- "$link")
	if [[ $previous != /* ]]; then
		previous=$(plain_path "${link%/*}/$previous")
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
	local config_home now cutoff processes elapsed started name timestamp extra
	local -a configs=(
		"$HOME/.claude.json" "$HOME/.codex/config.toml" "${CODEX_HOME:-$HOME/.codex}/config.toml"
		"$HOME/.gemini/config/import_manifest.json" "$HOME/.gemini/config/config.json"
		"$HOME/.gemini/config/hooks.json" "$HOME/.gemini/antigravity-cli/settings.json"
	)
	local -a candidates=("$providers"/*) discard=()
	local -A keep=(["$revision"]=1)
	local -A superseded=()

	now=$(date +%s)
	cutoff=$((now - 7 * 24 * 60 * 60))
	# Loaded plugins may still be in use without a link or config reference.
	processes=$(LC_ALL=C ps -u "$UID" -o etimes=,comm=) ||
		die 'Cannot inspect live agent processes for provider retention.'
	while read -r elapsed name; do
		case "${name##*/}" in
		claude | codex | grok | agy | antigravity-cli)
			[[ $elapsed =~ ^[0-9]+$ ]] || die 'Invalid live agent process age.'
			# ps reports whole seconds. Round back to keep same-second supersessions.
			started=$((now - elapsed - 1))
			if ((started < cutoff)); then cutoff=$started; fi
			;;
		esac
	done <<<"$processes"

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
		{
			read -r last rollback
			[[ $last =~ ^[0-9a-f]{40}$ && (-z $rollback || $rollback =~ ^[0-9a-f]{40}$) ]] ||
				die "Invalid provider install history at $history."
			while read -r id timestamp extra; do
				[[ $id =~ ^[0-9a-f]{40}$ && $timestamp =~ ^[1-9][0-9]{0,11}$ && -z $extra ]] ||
					die "Invalid provider install history at $history."
				if [[ -d $providers/$id || -d $providers/agy/$id ]]; then superseded["$id"]=$timestamp; fi
			done
		} <"$history"
		if [[ $last != "$revision" ]]; then
			rollback=$last
			superseded["$last"]=$now
		fi
	else
		# Bootstrap rollback from the old command link or the newest other snapshot.
		path=${prior_command%/plugin/scripts/agent-ops}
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
		path=$(real_path "$path")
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
		[[ $id != "$revision" ]] || continue
		# Legacy installs have no supersession dates. Start their grace period here.
		superseded["$id"]=${superseded[$id]:-$now}
		[[ ! ${keep[$id]+yes} ]] || continue
		((superseded[$id] < cutoff)) || continue
		# Match the revision as text so escaping in host configs cannot hide the path.
		for path in "${configs[@]}"; do
			[[ -e $path || -L $path ]] || continue
			[[ -f $path ]] || die "Cannot inspect provider references in $path."
			if grep -aF -- "$id" "$path" >/dev/null; then continue 2; else status=$?; fi
			((status == 1)) || die "Cannot inspect provider references in $path."
		done
		discard+=("$candidate")
	done

	unset 'superseded[$revision]'
	{
		printf '%s %s\n' "$revision" "$rollback"
		for id in "${!superseded[@]}"; do
			printf '%s %s\n' "$id" "${superseded[$id]}"
		done
	} >"$stage/install-revisions"
	rename_over "$stage/install-revisions" "$history"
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
delivers_set=0
delivers=()
dry=0
remove=0
cli=1
cli_only=0
systemd=0
dashboard_service=0
cleanup_timer=0
garden_escalate_timer=0
desk_sleep_timer=0
desk_control=
maintenance_timer=0
sprawl_full_timer=0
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
	--enable-desk-sleep | --disable-desk-sleep)
		[[ -z $desk_control ]] || bad_args
		desk_control=${1#--}
		desk_sleep_timer=1
		;;
	--maintenance-timer) maintenance_timer=1 ;;
	--sprawl-full-scan-timer) sprawl_full_timer=1 ;;
	--cli-only)
		cli_only=1
		requests+=(none)
		;;
	--delivers)
		[[ ${2-} && $2 != -* ]] || bad_args
		delivers_set=1
		if [[ $2 != none ]]; then delivers+=("$2"); fi
		shift
		;;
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
if [[ -n $desk_control ]] && ((remove)); then bad_args; fi
refresh_only=0
if ((${#requests[@]} == 0)); then
	if ((systemd || dashboard_service || cleanup_timer || garden_escalate_timer || desk_sleep_timer || maintenance_timer || sprawl_full_timer)) && [[ $rev == HEAD ]]; then refresh_only=1; else requests+=(auto); fi
fi
# Bash 3.2 and set -u reject expanding an empty array.
for request in ${requests[@]+"${requests[@]}"}; do
	case $request in
	auto | none | all) ((${#requests[@]} == 1)) || bad_args ;;
	claude | codex | grok | agy) ;;
	*) bad_args ;;
	esac
done
for host in "${known[@]}"; do
	case " ${requests[*]-} " in
	*" $host "* | ' all ') command -v "$host" >/dev/null || die "Install $host and make it available on PATH." ;;
	' auto ') if ! command -v "$host" >/dev/null; then
		printf 'Skipping missing %s.\n' "$host"
		continue
	fi ;;
	*) continue ;;
	esac
	hosts+=("$host")
done
if ((systemd || dashboard_service || cleanup_timer || garden_escalate_timer || desk_sleep_timer || maintenance_timer || sprawl_full_timer)); then command -v systemctl >/dev/null || die 'Missing systemctl.'; fi

desk_sleep_configured() {
	python3 -IB - <<'PY'
import os, sys, tomllib
from pathlib import Path

base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
try:
    data = tomllib.loads((base / "agent-ops/config.toml").read_text(encoding="utf-8"))
except (OSError, ValueError):
    sys.exit(1)
desks = data.get("desks")
sys.exit(not (isinstance(desks, dict) and desks.get("sleep_timer") is True))
PY
}

# [desks] sleep_timer = true schedules desk sleep, only for real user installs.
desk_disabled="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/.agent-ops-desk-sleep-disabled"
if [[ -z $desk_control && ! -e $desk_disabled && $HOME == "$(getent passwd "$(id -u)" | cut -d: -f6)" ]] &&
	((! remove && (desk_sleep_timer || (cli && ! cli_only && ! refresh_only)))) && desk_sleep_configured; then
	desk_control=enable-desk-sleep
fi
if [[ -n $desk_control ]]; then
	command -v systemctl >/dev/null || die 'Missing systemctl.'
	desk_sleep_timer=0
fi

providers=$(real_path "${XDG_DATA_HOME:-$HOME/.local/share}/agent-practices/host-providers/agent-practice-ops")
bin_dir="${AGENT_RUNS_BIN_DIR:-$HOME/.local/bin}"
command_link="$bin_dir/agent-ops"
if ((refresh_only)); then
	if ((dry)); then
		if ((systemd)); then echo 'Would refresh installed Agent Ops systemd links.'; fi
		if ((dashboard_service)); then echo 'Would copy the Agent Ops dashboard service without enabling it.'; fi
		if ((cleanup_timer && remove)); then
			echo 'Would remove the cleanup tiers and restore the previous daily timer if migrated.'
		elif ((cleanup_timer)); then
			echo 'Would install Agent Ops cleanup tiers and retire any previous daily timer.'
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
		if ((sprawl_full_timer && remove)); then
			echo 'Would remove Agent Ops weekly full Sprawl scan units.'
		elif ((sprawl_full_timer)); then
			echo 'Would copy Agent Ops weekly full Sprawl scan units without enabling the timer.'
		fi
	else
		if ((systemd)); then refresh_systemd; fi
		if ((dashboard_service)); then copy_dashboard_service; fi
		if ((cleanup_timer && remove)); then
			mkdir -p -- "$providers"
			exec {cleanup_install_lock}<"$providers"
			flock "$cleanup_install_lock"
			remove_cleanup_timers
		elif ((cleanup_timer)); then
			if ((! systemd)); then refresh_systemd; fi
		fi
		if ((garden_escalate_timer && remove)); then
			unlink_timer_units 'garden escalation' agent-garden-escalate.service agent-garden-escalate.timer
		elif ((garden_escalate_timer)); then
			link_timer_units 'garden escalation' agent-garden-escalate.service agent-garden-escalate.timer
		fi
		if ((desk_sleep_timer && remove)); then
			remove_copied_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
			unlink_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
		elif ((desk_sleep_timer)); then
			link_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
		fi
		if ((maintenance_timer && remove)); then
			unlink_timer_units maintenance agent-ops-maintenance.service agent-ops-maintenance.timer
		elif ((maintenance_timer)); then
			link_timer_units maintenance agent-ops-maintenance.service agent-ops-maintenance.timer
		fi
		if ((sprawl_full_timer && remove)); then
			remove_copied_timer_units 'weekly full Sprawl scan' agent-sprawl-full-scan.service agent-sprawl-full-scan.timer
		elif ((sprawl_full_timer)); then
			copy_timer_units 'weekly full Sprawl scan' agent-sprawl-full-scan.service agent-sprawl-full-scan.timer
		fi
	fi
	manage_desk_timer
	exit 0
fi

root=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)
installer_revision=$(git -C "$root" rev-parse HEAD)
revision=$(git -C "$root" rev-parse --verify --end-of-options "$rev^{commit}") || die "Unknown revision $rev."
git -C "$root" cat-file -e "$installer_revision:install.sh" ||
	die 'Commit the installer before installing.'

if ((! remove && ! dry)); then
	python3 -IB - "$root" "$revision" "$providers" "$bin_dir" <<'PYCODE' || die 'Exact full verification required before installation.'
import os, pwd, sys
from pathlib import Path
root, revision = Path(sys.argv[1]), sys.argv[2]
home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
if os.environ.get("AOPS_SKIP_INSTALL_GATES") == "1" and all(
    not Path(p).resolve().is_relative_to(home)
    for p in (Path.home(), *sys.argv[3:], *(os.environ.get(k) or Path.home() for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "CODEX_HOME", "GROK_HOME", "CLAUDE_CONFIG_DIR")))
):
    sys.exit(0)
sys.path.insert(0, str(root / "plugin/scripts"))
from agent_ops.verification_release import require_full
require_full(root, revision)
PYCODE
fi

snapshot="$providers/$revision"
candidate_command="$snapshot/plugin/scripts/agent-ops"
market=agent-practice-ops-local
selector=agent-ops@$market

claude_marketplace_path() {
	claude plugin marketplace list --json | jq -er --arg m "$market" \
		'[.[] | select(.name==$m) | .path][0] // ""'
}

warn_claude_provider_drift() {
	local path
	[[ " ${hosts[*]} " != *' claude '* ]] || return 0
	command -v claude >/dev/null && command -v jq >/dev/null || return 0
	if ! path=$(claude_marketplace_path); then
		printf 'Warning: could not check the Agent Ops Claude marketplace revision.\n' >&2
		return 0
	fi
	if [[ -n $path && $path != "$snapshot" ]]; then
		printf 'Warning: Agent Ops CLI uses %s, but the Claude marketplace still uses %s. Include --host claude in the install to update it.\n' \
			"$revision" "$path" >&2
	fi
}

claude_host() {
	local path installed
	path=$(claude_marketplace_path)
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

warn_grok_provider_drift() {
	local sources
	[[ " ${hosts[*]} " != *' grok '* ]] || return 0
	command -v grok >/dev/null && command -v jq >/dev/null || return 0
	if ! sources=$(grok plugin list --json | jq -r --arg source "$snapshot/plugin" \
		'.[] | select(.name=="agent-ops" and .source!=$source) | .source // "(unknown source)"'); then
		printf 'Warning: could not check the Agent Ops Grok plugin revision.\n' >&2
		return 0
	fi
	if [[ -n $sources ]]; then
		printf 'Warning: Agent Ops CLI uses %s, but the Grok plugin still uses %s. Include --host grok in the install to update it.\n' \
			"$revision" "$sources" >&2
	fi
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

warn_agy_provider_drift() {
	local path result
	[[ " ${hosts[*]} " != *' agy '* ]] || return 0
	command -v agy >/dev/null && command -v jq >/dev/null || return 0
	if ! path=$(agy plugin list --json | jq -er '
		[.[] | select(.name=="agent-ops")] |
		if length == 0 then "" else .[0].path | strings | select(length > 0) end
	'); then
		printf 'Warning: could not check the installed Agent Ops Antigravity plugin.\n' >&2
		return 0
	fi
	[[ -n $path ]] || return 0
	if ! result=$(
		python3 -IB - "$snapshot/plugin" "$path" <<'PY'
import sys
from pathlib import Path

source, installed = map(Path, sys.argv[1:])
sys.path.insert(0, str(source / "scripts"))
from agent_ops.codex_plugin_tree import tree_digest

expected = tree_digest(source)
expected.pop("hooks/hooks.json")
print("match" if expected == tree_digest(installed) else "drift")
PY
	); then
		printf 'Warning: could not check the installed Agent Ops Antigravity plugin.\n' >&2
	elif [[ $result == drift ]]; then
		printf 'Warning: Agent Ops CLI uses %s, but the Antigravity plugin at %s differs. Include --host agy in the install to update it.\n' \
			"$revision" "$path" >&2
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
		# This is Claude's hook file. agy loads only hooks.json at the plugin root,
		# and its strict validation rejects a bundle that also has this one.
		rm -- "$stage/agy/hooks/hooks.json"
		agy plugin validate "$stage/agy" --strict
		mkdir -p -- "$providers/agy"
		rename_over "$stage/agy" "$bundle"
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
	manage_desk_timer
	if ((! remove)); then printf 'Would stage commit %s at %s.\n' "$revision" "$snapshot"; fi
	for host in ${hosts[@]+"${hosts[@]}"}; do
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
		else printf 'Would link %s to %s.\n' "$command_link" "$candidate_command"; fi
	fi
	if ((systemd)); then echo 'Would refresh installed systemd links.'; fi
	if ((dashboard_service)); then echo 'Would copy the Agent Ops dashboard service without enabling it.'; fi
	if ((cleanup_timer && remove)); then
		echo 'Would remove the cleanup tiers and restore the previous daily timer if migrated.'
	elif ((cleanup_timer)); then
		echo 'Would install Agent Ops cleanup tiers and retire any previous daily timer.'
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
	if ((sprawl_full_timer && remove)); then
		echo 'Would remove Agent Ops weekly full Sprawl scan units.'
	elif ((sprawl_full_timer)); then
		echo 'Would copy Agent Ops weekly full Sprawl scan units without enabling the timer.'
	fi
	exit 0
fi
gate_mode() {
	python3 -IB - "$1" <<'PY'
import os, sys, tomllib
from pathlib import Path

rule = sys.argv[1]
cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "agent-ops" / "config.toml"
mode = "observe"
if cfg.is_file():
    try:
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
        default_mode = data.get("mode", "observe")
        rules = data.get("rules", {})
        val = rules.get(rule, default_mode) if isinstance(rules, dict) else default_mode
        if val in ("observe", "enforce"):
            mode = val
    except (OSError, ValueError) as exc:
        print(f"Cannot read {cfg}: {exc}. The {rule} gate only reports.", file=sys.stderr)
print(mode)
PY
}

run_pre_install_gate() {
	local out_file=$1 mode
	mode=$(gate_mode pre-install)
	python3 -IB - "$root" "$revision" "$mode" "$delivers_set" "$out_file" ${delivers[@]+"${delivers[@]}"} <<'PY'
import json, sys
from pathlib import Path

root = Path(sys.argv[1])
revision, mode, delivers_set, out_file = sys.argv[2], sys.argv[3], sys.argv[4] == "1", Path(sys.argv[5])
delivers = tuple(sys.argv[6:]) if delivers_set else None
sys.path.insert(0, str(root / "plugin/scripts"))
from agent_ops.verification_gates import pre_install_gate

decision = pre_install_gate(root, revision, delivers, mode=mode)
out_file.write_text(
    json.dumps(
        {
            "verdict": decision.verdict,
            "reasons": list(decision.reasons),
            "receipt_ids": list(decision.receipt_ids),
            "partial_plans": list(decision.partial_plans),
            "receipts": list(decision.receipts),
            "deferred": list(decision.deferred),
        }
    ),
    encoding="utf-8",
)
for unit in decision.deferred:
    print(f"pre-install: left for post-install or the owner: {unit}", file=sys.stderr)
for plan in decision.partial_plans:
    print(f"pre-install: not fully shipped: {plan}", file=sys.stderr)
for warning in decision.warnings:
    print(f"pre-install: warning: {warning}", file=sys.stderr)
for reason in decision.reasons:
    print(f"pre-install ({decision.verdict}): {reason}", file=sys.stderr)
PY
}

run_post_install_gate() {
	local pre_file=$1 post_file=$2 binary=$3 mode
	mode=$(gate_mode post-install)
	python3 -IB - "$root" "$revision" "$mode" "$pre_file" "$post_file" "$binary" <<'PY'
import json, sys
from pathlib import Path

root = Path(sys.argv[1])
revision, mode, pre_file, post_file, binary = (
    sys.argv[2],
    sys.argv[3],
    Path(sys.argv[4]),
    Path(sys.argv[5]),
    Path(sys.argv[6]),
)
sys.path.insert(0, str(root / "plugin/scripts"))
from agent_ops.verification_gates import post_install_gate

pre_data = json.loads(pre_file.read_text(encoding="utf-8"))
decision = post_install_gate(
    root, revision, pre_data.get("receipts", []), mode=mode, live_binary=binary
)
post_file.write_text(
    json.dumps(
        {
            "verdict": decision.verdict,
            "reasons": list(decision.reasons),
            "receipt_ids": list(decision.receipt_ids),
        }
    ),
    encoding="utf-8",
)
for warning in decision.warnings:
    print(f"post-install: warning: {warning}", file=sys.stderr)
for reason in decision.reasons:
    print(f"post-install ({decision.verdict}): {reason}", file=sys.stderr)
PY
}

# Print a gate's verdict. A gate that wrote none has proved nothing.
gate_verdict() {
	local rule=$1 file=$2 verdict
	verdict=$(jq -r '.verdict // empty' "$file" 2>/dev/null) || verdict=
	if [[ -z $verdict ]]; then
		verdict=would-refuse
		if [[ $(gate_mode "$rule") == enforce ]]; then verdict=refuse; fi
	fi
	printf '%s\n' "$verdict"
}

gate_list() {
	local file=$1 field=$2 separator=$3 text
	text=$(jq -r --arg f "$field" --arg s "$separator" '.[$f] | join($s)' "$file" 2>/dev/null) || text=
	printf '%s\n' "${text:-$4}"
}

file_install_brief() {
	local severity=$1 title=$2 summary=$3
	"$root/plugin/scripts/agent-ops" brief add \
		--division agent-practice --repo agent-practice-ops \
		--severity "$severity" --title "$title" --summary "$summary" >/dev/null 2>&1 ||
		printf 'agent-practice-ops: could not file the %s brief: %s: %s\n' "$severity" "$title" "$summary" >&2
}

# The command to put back, never the refused one. When nothing was refused, the old
# link wins unless its install was cut off. Otherwise the last completed install
# that can still run comes first.
earlier_command() {
	local id path last='' older=''
	[[ -n $prior_command ]] || return 0
	if [[ -f $history && ! -L $history ]]; then read -r last older <"$history" || :; fi
	path=${prior_command%/plugin/scripts/agent-ops}
	path=${path##*/}
	if [[ $path == "$unfinished_command" ]]; then path=; fi
	local -a ids=("$last" "$older" "$path")
	if [[ -z $refused ]]; then ids=("$path" "$last" "$older"); fi
	for id in "${ids[@]}"; do
		path="$providers/$id/plugin/scripts/agent-ops"
		if [[ $id =~ ^[0-9a-f]{40}$ && $id != "$refused" && -x $path ]]; then
			printf '%s\n' "$path"
			return 0
		fi
	done
}

# Marker lines are "<revision> <command or host>": what an install that did not
# finish may have changed. Print the lines that this run does not cover.
uncovered() {
	local id item
	while read -r id item; do
		if [[ -n $item && " ${scope[*]-} " != *" $item "* ]]; then printf '%s %s\n' "$id" "$item"; fi
	done <<<"$unfinished"
}

save_marker() {
	if [[ -n $1 ]]; then printf '%s\n' "$1" >"$marker"; else rm -f -- "$marker"; fi
}

# Drop this run's marker. Earlier unfinished installs stay reported.
restore_marker() {
	save_marker "$unfinished"
}

# Put the last completed command back, or remove the link, and set outcome.
roll_back() {
	local earlier
	earlier=$(earlier_command)
	outcome='rolled back'
	if [[ -n $earlier ]]; then
		link_over "$earlier" "$command_link" || outcome=
	else
		outcome='no earlier install to restore, so the command was removed'
		rm -f -- "$command_link" || outcome=
	fi
	if [[ -z $outcome ]]; then
		outcome='could not roll back; the refused build is still installed'
		if [[ -z $refused ]]; then outcome='could not restore the earlier command; this build is still installed'; fi
		return 0
	fi
	# The install history can name this run's own build as the one to keep.
	if [[ $earlier == "$candidate_command" ]]; then outcome='the command is still on this build'; fi
	link_pending=0
	if ((${#moved[@]} == 0)); then restore_marker; fi
	if [[ $prior_command == "$candidate_command" ]]; then outcome+='; agent hosts and services may still use it'; fi
}

# Undo an install that stopped early, then drop scratch files.
finish_install() {
	local outcome='the command was not changed' summary
	if ((link_pending)); then roll_back; fi
	if ((untouched)); then restore_marker; fi
	if ((${#moved[@]})); then
		summary="$outcome. agent hosts that may have moved: ${moved[*]}. Rerun the install for them."
		printf 'agent-practice-ops: %s\n' "$summary" >&2
		file_install_brief blocker "Install of ${revision:0:12} stopped at an agent host" "$summary"
	fi
	rm -rf -- "$stage" "$pre_gate_file"
}

refuse_post_install() {
	local details=$1 outcome='nothing was changed'
	refused=$revision
	if ((cli)); then
		roll_back
		# A refused build must not be a later rollback target.
		if [[ -f $history ]] && ! sed -Ei "1s/^$revision ([0-9a-f]{40})$/\\1/" "$history"; then
			outcome+='; the install history still lists the refused build'
		fi
	else
		restore_marker
	fi
	file_install_brief blocker "Post-install verification failed for ${revision:0:12}; $outcome" "$details"
	die "Post-install verification failed for $revision; $outcome."
}

check_post_install() {
	local post_file="$stage/post-gate.json" binary=$candidate_command verdict details
	if ((cli)); then binary=$command_link; fi
	run_post_install_gate "$pre_gate_file" "$post_file" "$binary" || :
	verdict=$(gate_verdict post-install "$post_file")
	[[ $verdict != pass ]] || return 0
	details="pre_receipts=$(gate_list "$pre_gate_file" receipt_ids , none)"
	details+=" post_receipts=$(gate_list "$post_file" receipt_ids , none)"
	details+=" reasons=$(gate_list "$post_file" reasons '; ' 'the gate gave no result')"
	if [[ $verdict == refuse ]]; then refuse_post_install "$details"; fi
	file_install_brief info "Post-install gate would-refuse ${revision:0:12}" "$details"
}

pre_gate_file=
stage=
prior_command=
link_pending=0
untouched=0
moved=()
refused=
unfinished=
unfinished_command=
history="$providers/.install-revisions"
marker="$providers/.install-unfinished"
trap finish_install EXIT
if ((! remove && ! dry)) && [[ ${AOPS_SKIP_INSTALL_GATES:-0} != 1 ]]; then
	pre_gate_file=$(mktemp "${TMPDIR:-/tmp}/agent-ops-pre-gate.XXXXXXXX.json")
	run_pre_install_gate "$pre_gate_file" || :
	case $(gate_verdict pre-install "$pre_gate_file") in
	pass) ;;
	refuse) die "Pre-install verification refused commit $revision." ;;
	*)
		file_install_brief info "Pre-install gate would-refuse $revision" \
			"$(gate_list "$pre_gate_file" reasons '; ' 'the gate gave no result') partial_plans=$(gate_list "$pre_gate_file" partial_plans , none) receipts=$(gate_list "$pre_gate_file" receipt_ids , none)"
		;;
	esac
fi
mkdir -p -- "$providers"
exec {install_lock}<"$providers"
flock "$install_lock"
if [[ -L $command_link ]]; then prior_command=$(readlink -- "$command_link"); fi
if [[ -f $marker ]]; then
	while read -r id item || [[ -n $id ]]; do
		item=${item:-command} # An older marker named only the revision.
		if [[ $item != command ]] && ! command -v "$item" >/dev/null; then
			printf 'agent-practice-ops: %s is not installed, so its entry is dropped from the unfinished install of %s.\n' "$item" "$id" >&2
			continue
		fi
		if [[ $item == command ]]; then unfinished_command=$id; fi
		printf 'agent-practice-ops: the install of %s did not finish; %s may be unproven.\n' "$id" "$item" >&2
		unfinished+="$id $item"$'\n'
	done <"$marker"
	unfinished=${unfinished%$'\n'}
	save_marker "$unfinished"
fi
if ((cli && ! remove)) && [[ -e $command_link || -L $command_link ]]; then
	if [[ $prior_command != */plugin/scripts/agent-ops ]] || ! managed_snapshot "${prior_command%/plugin/scripts/agent-ops}"; then
		die "Move the existing $command_link aside before installing this revision."
	fi
fi
# What this run installs or removes.
scope=(${hosts[@]+"${hosts[@]}"})
if ((cli)); then scope+=(command); fi
if ((! remove)); then
	stage=$(mktemp -d "$providers/.staging.XXXXXXXX")
	mkdir -m 755 -- "$stage/source"
	git -C "$root" archive "$revision" .claude-plugin .agents/plugins plugin | tar -x -C "$stage/source"
	if [[ -e $snapshot || -L $snapshot ]]; then
		verify_snapshot
	else
		rename_over "$stage/source" "$snapshot"
	fi
	[[ -x $candidate_command ]] || die "Incomplete snapshot at $snapshot."
	{
		uncovered
		for item in ${scope[@]+"${scope[@]}"}; do printf '%s %s\n' "$revision" "$item"; done
	} >"$marker"
	# Without the command, nothing has changed until an agent host does.
	untouched=$((! cli))
	if ((cli)); then
		mkdir -p -- "$bin_dir"
		link_pending=1
		if [[ $prior_command != "$candidate_command" ]]; then link_over "$candidate_command" "$command_link"; fi
	fi
	# Prove the command before any agent host or service moves to this revision.
	if [[ -n $pre_gate_file ]]; then check_post_install; fi
fi
untouched=0
for host in ${hosts[@]+"${hosts[@]}"}; do
	if ((! remove)); then moved+=("$host"); fi
	"${host}_host"
	herdr_integration_host "$host"
done
if ((cleanup_timer && remove)); then
	remove_cleanup_timers
fi
if ((garden_escalate_timer && remove)); then
	unlink_timer_units 'garden escalation' agent-garden-escalate.service agent-garden-escalate.timer
fi
if ((desk_sleep_timer && remove)); then
	remove_copied_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
	unlink_timer_units 'desk sleep' agent-ops-desk-sleep.service agent-ops-desk-sleep.timer
fi
if ((maintenance_timer && remove)); then
	unlink_timer_units maintenance agent-ops-maintenance.service agent-ops-maintenance.timer
fi
if ((sprawl_full_timer && remove)); then
	remove_copied_timer_units 'weekly full Sprawl scan' agent-sprawl-full-scan.service agent-sprawl-full-scan.timer
fi
if ((cli && remove)) && [[ $prior_command == */plugin/scripts/agent-ops ]] &&
	managed_snapshot "${prior_command%/plugin/scripts/agent-ops}"; then
	rm -- "$command_link"
fi
if ((systemd || (! remove && (dashboard_service || cleanup_timer || garden_escalate_timer || desk_sleep_timer || maintenance_timer || sprawl_full_timer)))); then
	if ((systemd)); then refresh_systemd; fi
	if ((dashboard_service)); then copy_dashboard_service; fi
	if ((cleanup_timer)); then
		if ((! systemd)); then refresh_systemd; fi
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
	if ((sprawl_full_timer)); then
		copy_timer_units 'weekly full Sprawl scan' agent-sprawl-full-scan.service agent-sprawl-full-scan.timer
	fi
fi
if ((! remove)); then
	if ((cli)); then
		warn_claude_provider_drift
		warn_grok_provider_drift
		warn_agy_provider_drift
		follow_installed_units
	fi
	# Keep rollback armed until explicit and implicit unit refreshes have finished.
	link_pending=0
	moved=()
	manage_desk_timer
	prune_providers
fi
# This run proved or removed what it covers; the rest of an older one stays.
save_marker "$(uncovered)"
