#!/usr/bin/env bash
set -euo pipefail
scratch=$(mktemp -d /tmp/ao.XXXXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
export BUILD_SCRATCH_ROOT="$scratch/s" PATH="$scratch:$PATH" LOG="$scratch/log"
unset OPS_CI_TMP
mkdir -- "$BUILD_SCRATCH_ROOT"
python3 -c 'import pathlib,tomllib; assert tomllib.loads(pathlib.Path("pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]["tmp_path_retention_policy"] == "none"'
cat >"$scratch/uv" <<'STUB'
#!/bin/sh
set -eu
test "$*" = 'run --locked pytest -q'
echo "$TMPDIR" >>"$LOG"
test -d "$TMPDIR"
exit "${EXIT_CODE:-0}"
STUB
chmod +x -- "$scratch/uv"
just test -q
rc=0
EXIT_CODE=17 just test -q 2>"$scratch/failure" || rc=$?
[[ $rc == 17 ]]
mapfile -t seen <"$LOG"
[[ ${seen[0]} != "${seen[1]}" ]]
for path in "${seen[@]}"; do
	[[ $path == "$BUILD_SCRATCH_ROOT"/ao.* && ! -e $path ]]
done
TMPDIR="$scratch" OPS_CI_TMP="$scratch" just test -q
[[ $(tail -1 "$LOG") == "$scratch" ]]
TMPDIR="$scratch" BUILD_SCRATCH_ROOT="$scratch/missing" just test -q
last=$(tail -1 "$LOG")
[[ $last == "$scratch"/ao.* && ! -e $last ]]
long="$scratch/this-directory-is-too-long-for-sockets"
mkdir "$long"
ln -s "$long" "$scratch/alias"
TMPDIR="$long" BUILD_SCRATCH_ROOT="$scratch/alias" just test -q
last=$(tail -1 "$LOG")
[[ $last == /tmp/ao.* && ! -e $last ]]
