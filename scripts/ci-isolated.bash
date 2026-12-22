#!/usr/bin/env bash
set -euo pipefail
# Run socket and ownership tests under Linux without networking or host mounts.
# On Arch Linux this uses QEMU, a local kernel, BusyBox, cpio and uv's Python 3.13.
readonly selectors=tests/isolated-linux.txt
case ${1:-} in
guest | suite) mode=$1 ;;
*)
	echo 'Expected guest or suite' >&2
	exit 2
	;;
esac
kernels=(/usr/lib/modules/*/vmlinuz)
kernel=${OPS_TEST_KERNEL:-${kernels[0]}}
if [[ ! -r $kernel ]]; then
	echo 'Set OPS_TEST_KERNEL to a readable Linux kernel image' >&2
	exit 2
fi
work=$(mktemp -d)
export TMPDIR="$work"
cleanup() {
	# Some probes leave read-only fixture homes. Never follow fixture symlinks.
	find "$work" -type d -exec chmod u+rwx -- {} +
	rm -rf -- "$work"
}
trap cleanup EXIT
root=$work/root
mkdir -p "$root"/{bin,lib,dev,proc,sys,tmp,home/test,etc,ops,py/bin,py/lib}
ln -s -- lib "$root/lib64"
mkdir -p -- "$root/usr"
ln -s -- ../lib "$root/usr/lib"
cp -- /usr/bin/{busybox,zstd} "$root/bin/"
ln -s -- busybox "$root/bin/sh"
cp -L -- /usr/lib/{ld-linux-x86-64.so.2,lib{c,m,pthread,dl,util,rt,zstd,z,lzma,lz4}.so.[01256]} "$root/lib/"
venv=$(uv run --locked python -c 'import sys; print(sys.prefix)')
py=$(realpath "$venv/bin/python")
cp -- "$py" "$root/py/bin/python3.13"
cp -a -- "$(dirname "$py")/../lib/python3.13" "$root/py/lib/"
cp -aL -- "$venv/lib/python3.13/site-packages/"{pytest*,_pytest,pluggy*,iniconfig*,packaging*,pygments*,py.py} "$root/py/lib/python3.13/site-packages/"
# Copy the working tree, including unstaged changes, without copying local secrets.
git ls-files -z -- plugin pyproject.toml | tar -cf - --null -T - | tar -xf - -C "$root/ops"
cp -- "$selectors" "$root/tests"
echo 'test:x:1000:1000:test:/home/test:/bin/sh' >"$root/etc/passwd"
echo 'test:x:1000:' >"$root/etc/group"
echo '127.0.0.1 localhost' >"$root/etc/hosts"
cat >"$root/init" <<'INIT'
#!/bin/sh
set -e
export PATH=/bin:/py/bin TERM=dumb
/bin/busybox --install -s /bin
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t tmpfs -o mode=1777 tmpfs /tmp
chown 1000:1000 /home/test
ip link set lo up
cd /ops || exit 1
rc=0
su test -c 'python3.13 -B -m pytest --color=no -p no:cacheprovider -q --tb=short @/tests' || rc=$?
echo "OPS_TEST_RC=$rc"
poweroff -f
INIT
chmod +x "$root/init"
(
	cd "$root"
	find . -print0 | cpio --null -o -H newc --owner=0:0 >"$work/initrd"
)
timeout 180 qemu-system-x86_64 -accel tcg -cpu max -m 1536 -nic none -nodefaults -display none -serial stdio -no-reboot -kernel "$kernel" -initrd "$work/initrd" -append 'console=ttyS0 quiet panic=1' | tr -d '\r' | tee "$work/log"
grep -qx 'OPS_TEST_RC=0' "$work/log"
if [[ $mode == suite ]]; then
	# pytest --deselect matches prefixes. Refuse ambiguous entries before running.
	uv run --locked pytest -q --collect-only >"$work/collection"
	args=()
	while IFS= read -r node; do
		if [[ $node != plugin/tests/test_*.py::test_* ]] || ! awk -v node="$node" '
            index($0,node)==1 {matches++}
            $0==node {exact++}
            END {exit !(matches==1 && exact==1)}' "$work/collection"; then
			echo "Missing or ambiguous guest test: $node" >&2
			exit 1
		fi
		args+=("--deselect=$node")
	done <"$root/tests"
	uv run --locked pytest --basetemp="$work/local" "${args[@]}"
fi
