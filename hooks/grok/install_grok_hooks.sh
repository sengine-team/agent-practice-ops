#!/usr/bin/env bash
# GENERATED FILE. Do not edit.
# Source: marketplace/shared/hooks/install_grok_hooks.sh.tmpl
# Regenerate with: make hooks
# install_grok_hooks.sh — install agent-runs into ~/.grok/hooks/ (global, always trusted)
#
#   install_grok_hooks.sh [--plugin-root PATH] [--hooks-dir PATH] [--uninstall]
#
# Coexists with peon (~/.grok/hooks/peon-bridge.json). Does not touch Claude
# settings or plugin_hooks. After install, start a new Grok session or /hooks reload.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
plugin_root="$(cd "$here/../.." && pwd)"
hooks_dir="${GROK_HOME:-$HOME/.grok}/hooks"
uninstall=0
name="agent-runs-gate.json"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --plugin-root) plugin_root="$(cd "$2" && pwd)"; shift 2 ;;
    --hooks-dir) hooks_dir="$2"; shift 2 ;;
    --uninstall) uninstall=1; shift ;;
    -h|--help)
      sed -n '5,10p' "$0"
      exit 0
      ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

template="$here/agent-runs-gate.json"
target="$hooks_dir/$name"
[[ -f "$template" ]] || { echo "missing $template" >&2; exit 1; }

if [[ "$uninstall" -eq 1 ]]; then
  rm -f "$target"
  echo "uninstalled $target"
  exit 0
fi

mkdir -p "$hooks_dir"
# Refuse to clobber peon file if misconfigured
if [[ "$(basename "$target")" == "peon-bridge.json" ]]; then
  echo "refusing to overwrite peon-bridge.json" >&2
  exit 1
fi

export AR_PLUGIN_ROOT="$plugin_root"
export AR_TEMPLATE="$template"
export AR_TARGET="$target"
python3 <<'PY'
from __future__ import annotations

import os
import json
import shlex
from pathlib import Path

plugin_root = os.environ["AR_PLUGIN_ROOT"]
template = json.loads(Path(os.environ["AR_TEMPLATE"]).read_text(encoding="utf-8"))
target = Path(os.environ["AR_TARGET"])

# A string reached under a "command" key lands inside a shell command the
# gate runner executes, so __PLUGIN_ROOT__ is substituted there with a
# shlex-quoted path -- the gate template must never wrap it in its own
# quotes too. Every other field gets the raw path back, since it is not
# shell-parsed and quoting it would corrupt it instead of protecting it.
# tests/install/test_hosts.py pins the identical contract for the sibling
# install.sh route's write_language_hook.
quoted_plugin_root = shlex.quote(plugin_root)


def replace_root(value: object, *, inside_command: bool = False) -> object:
    if isinstance(value, str):
        replacement = quoted_plugin_root if inside_command else plugin_root
        return value.replace("__PLUGIN_ROOT__", replacement)
    if isinstance(value, list):
        return [replace_root(item, inside_command=inside_command) for item in value]
    if isinstance(value, dict):
        return {
            key: replace_root(item, inside_command=inside_command or key == "command")
            for key, item in value.items()
        }
    return value


target.write_text(json.dumps(replace_root(template), indent=2) + "\n", encoding="utf-8")
print(f"installed {target}")
print("New Grok session or /hooks reload required. Global hooks need no folder trust.")
print("Note: the hook never sets failClosed, so a broken install allows every call.")
print("Remove it with --uninstall; nothing else under ~/.grok is touched.")
PY
