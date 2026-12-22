#!/usr/bin/env bash
# Run the macos-latest job of .github/workflows/ci.yml in a local SimBox macOS guest.
# The guest is Intel macOS (x86_64, not arm64) under KVM, and it starts only while the owner is
# logged in at the desktop. Set SIMBOX_MAC to the simbox-mac command.
set -euo pipefail

usage() {
	cat <<'EOF'
usage: scripts/ci-macos.bash [--stop] [--print-plan]

Starts the SimBox macOS guest if it is not running, copies this checkout in (committed history
plus working-tree changes), then runs every ci.yml step that applies to macOS, in order, with
GitHub's shell flags. It stops at the first failing step and exits with that step's status, so a
pytest failure exits with pytest's status. The guest keeps running afterwards.
First it installs node and zstd in the guest if they are missing, because GitHub's image has them.

  --stop        shut the guest down when done
  --print-plan  print the script the guest would run, and touch nothing

The guest is Intel macOS, so it does not check arm64-only behaviour. It runs only while the owner
is logged in at the desktop. This never resets the guest's clean-base snapshot.
SIMBOX_MAC is the path to simbox-mac (default: simbox-mac on PATH); CI_MACOS_WORKFLOW, the workflow file.
EOF
}

die() {
	printf 'ci-macos: %s\n' "$*" >&2
	exit 1
}

stop=0
plan_only=0
for arg in "$@"; do
	case $arg in
	--stop) stop=1 ;;
	--print-plan) plan_only=1 ;;
	-h | --help)
		usage
		exit 0
		;;
	*)
		usage >&2
		exit 2
		;;
	esac
done

repo=$(git rev-parse --show-toplevel)
workflow=${CI_MACOS_WORKFLOW:-$repo/.github/workflows/ci.yml}
simbox_mac=${SIMBOX_MAC:-$(command -v simbox-mac || true)}
guest_dir=work/agent-practice-ops
guest_script=work/ci-macos.sh

# Translate the macOS steps of the workflow's ci job (not the gate job) into a bash script for the guest.
# Fails on a condition or step key it cannot reproduce, so a workflow change cannot be skipped.
macos_steps() {
	awk '
	function indent(s) { match(s, /^ */); return RLENGTH }
	function q(s) { gsub(/\047/, "\047\\\047\047", s); return "\047" s "\047" }
	function unquote(s) {
		if (s ~ /^".*"$/ || s ~ /^\047.*\047$/) s = substr(s, 2, length(s) - 2)
		return s
	}
	function fail(msg) { print "ci-macos: " msg > "/dev/stderr"; failed = 1; exit 1 }
	function os_in(c, op,   v) {
		v = c; sub("^runner\\.os " op " \047", "", v); sub(/\047$/, "", v); return v
	}
	function applies(c) {
		if (c == "") return 1
		if (c ~ /^runner\.os == \047[A-Za-z]+\047$/) return os_in(c, "==") == "macOS"
		if (c ~ /^runner\.os != \047[A-Za-z]+\047$/) return os_in(c, "!=") != "macOS"
		fail("step " q(name) ": cannot evaluate if: " c)
	}
	function start_step() {
		in_step = 1; name = ""; cond = ""; shell = ""; run = ""; uses = ""; pyver = ""
		extra = ""; has_run = 0
	}
	function emit(n, sh, body,   f, cmd) {
		if (sh == "bash") cmd = "bash --noprofile --norc -eo pipefail"
		else if (sh == "") cmd = "bash -e"
		else fail("step " q(n) " uses shell " sh ", which this script does not mirror")
		sub(/\n*$/, "\n", body)
		f = "\"$RUNNER_TEMP/step" ++steps ".sh\""
		print "cat >" f " <<\047CI_MACOS_STEP_EOF\047"
		printf "%s", body
		print "CI_MACOS_STEP_EOF"
		print "run_step " q(n) " " cmd " " f
	}
	function end_step() {
		if (!in_step) return
		in_step = 0
		if (!applies(cond)) return
		if (extra != "") fail("step " q(name) " sets " extra ", which this script does not mirror")
		if (uses ~ /^actions\/checkout@/) return
		if (uses ~ /^astral-sh\/setup-uv@/) {
			if (pyver == "") fail("step " q(name) " sets no python-version")
			print "export UV_PYTHON=" q(pyver)
			emit(name, "", "uv python install " pyver)
			return
		}
		if (uses != "") fail("step " q(name) " uses " uses ", which this script does not mirror")
		if (has_run) emit(name, shell, run)
	}
	{
		line = $0
		if (in_run) {
			if (line ~ /[^ ]/ && indent(line) <= key_ind) {
				in_run = 0
			} else {
				if (body_ind < 0 && line ~ /[^ ]/) body_ind = indent(line)
				text = line ~ /[^ ]/ ? substr(line, body_ind + 1) : ""
				if (!folded) run = run text "\n"
				else if (text != "") run = run (run == "" ? "" : " ") text
				next
			}
		}
		if (line ~ /^  [A-Za-z_-]+: *$/) in_ci = line ~ /^  ci: *$/
		if (!in_steps) {
			if (in_ci && !seen_steps && line ~ /^ *steps: *$/) { in_steps = seen_steps = 1; steps_ind = indent(line) }
			next
		}
		if (line !~ /[^ ]/ || line ~ /^ *#/) next
		ind = indent(line)
		if (ind <= steps_ind) { end_step(); in_steps = 0; next }
		if (line ~ /^ *- /) {
			end_step(); start_step()
			key_ind = ind + 2
			line = sprintf("%" key_ind "s", "") substr(line, key_ind + 1)
		}
		if (indent(line) == key_ind && match(line, /^ *[A-Za-z-]+:/)) {
			key = substr(line, key_ind + 1, RLENGTH - key_ind - 1)
			val = substr(line, RLENGTH + 1); sub(/^ +/, "", val); sub(/ +$/, "", val)
			if (key == "name") name = unquote(val)
			else if (key == "if") cond = val
			else if (key == "shell") shell = val
			else if (key == "uses") { uses = val; sub(/ +#.*$/, "", uses) }
			else if (key == "run") {
				has_run = 1
				if (val ~ /^[|>]-?$/) { in_run = 1; folded = val ~ /^>/; body_ind = -1; run = "" }
				else run = val "\n"
			} else if (key != "with") extra = key
			last_key = key
			next
		}
		if (last_key == "with" && line ~ /^ *python-version:/) {
			v = line; sub(/^ *python-version: */, "", v); sub(/ +$/, "", v); pyver = unquote(v)
		}
	}
	END {
		if (failed) exit 1
		end_step()
		if (!steps) fail("no ci.yml step applies to macOS")
	}' "$workflow"
}

guest_plan() {
	local steps
	steps=$(macos_steps) || exit 1
	grep -q pytest <<<"$steps" || die "no macOS step in $workflow runs pytest"
	cat <<'EOF'
#!/bin/bash
# Written by scripts/ci-macos.bash from .github/workflows/ci.yml: the macos-latest job's steps.
set -u
cd "$HOME/work/agent-practice-ops" || exit 1
export CI=true RUNNER_OS=macOS
RUNNER_TEMP=$(mktemp -d "${TMPDIR:-/tmp}/ci-macos.XXXXXX")
GITHUB_PATH=$RUNNER_TEMP/github_path
export RUNNER_TEMP GITHUB_PATH
trap 'rm -rf "$RUNNER_TEMP"' EXIT
: >"$GITHUB_PATH"

# Run one step; a step's GITHUB_PATH lines go first on PATH for the later steps, as on GitHub.
run_step() {
	name=$1
	shift
	printf '\n== %s\n' "$name"
	"$@"
	status=$?
	while IFS= read -r dir; do
		[ -n "$dir" ] && PATH=$dir:$PATH
	done <"$GITHUB_PATH"
	export PATH
	: >"$GITHUB_PATH"
	if [ "$status" -ne 0 ]; then
		echo "ci-macos: step failed: $name (exit $status)"
		exit "$status"
	fi
}

# GitHub's macos-latest image ships node and zstd; the SimBox guest does not.
prepare_guest() {
	bin=$(uv tool dir --bin) && mkdir -p "$bin" || return
	PATH=$bin:$PATH
	command -v node || uv tool install --python 3.13 nodejs-wheel==24.16.0 || return
	command -v zstd && return
	(
		cd "$RUNNER_TEMP" || exit
		curl -fsSLO https://github.com/facebook/zstd/releases/download/v1.5.7/zstd-1.5.7.tar.gz &&
			echo "eb33e51f49a15e023950cd7825ca74a4a2b43db8354825ac24fc1b7ee09e6fa3  zstd-1.5.7.tar.gz" |
			shasum -a 256 -c - &&
			tar -xzf zstd-1.5.7.tar.gz &&
			make -s -j4 -C zstd-1.5.7/programs zstd &&
			install -m 755 zstd-1.5.7/programs/zstd "$bin/zstd"
	)
}
if ! prepare_guest; then
	echo "ci-macos: cannot install node and zstd in the guest"
	exit 1
fi

EOF
	printf '%s\n' "$steps"
	printf '\necho "ci-macos: all steps passed"\n'
}

plan=$(guest_plan)
if ((plan_only)); then
	printf '%s\n' "$plan"
	exit 0
fi

[[ -x $simbox_mac ]] ||
	die "no simbox-mac at ${simbox_mac:-PATH} (set SIMBOX_MAC)"
if ((stop)); then
	trap '"$simbox_mac" stop' EXIT
fi

"$simbox_mac" start
commit=$(git -C "$repo" rev-parse --short HEAD)
"$simbox_mac" copy-in "$repo" "$guest_dir"
"$simbox_mac" ssh "cat > $guest_script" <<<"$plan"

log=$(mktemp "${TMPDIR:-/tmp}/ci-macos.XXXXXX.log")
started=$SECONDS
set +e
"$simbox_mac" ssh "bash $guest_script" </dev/null 2>&1 | tee "$log"
status=${PIPESTATUS[0]}
set -e
elapsed=$((SECONDS - started))

pytest_line=$(grep -E '^=+ .*(passed|failed|error|skipped|deselected).* in [0-9.]+s' "$log" | tail -n 1)
failed_step=$(sed -n 's/^ci-macos: step failed: //p' "$log" | tail -n 1)
printf '\n== ci-macos summary\n'
printf 'checkout  %s at %s plus working-tree changes\n' "$repo" "$commit"
printf 'guest     SimBox macos26, Intel macOS %s\n' "$("$simbox_mac" ssh 'sw_vers -productVersion' 2>/dev/null || echo unknown)"
printf 'pytest    %s\n' "${pytest_line:-no pytest summary line}"
if ((status == 0)); then
	printf 'result    pass in %ss\n' "$elapsed"
else
	printf 'result    fail (exit %s) in %ss%s\n' "$status" "$elapsed" "${failed_step:+ at step: $failed_step}"
fi
printf 'log       %s\n' "$log"
if ((! stop)); then
	echo 'guest     left running; pass --stop to shut it down'
fi
exit "$status"
