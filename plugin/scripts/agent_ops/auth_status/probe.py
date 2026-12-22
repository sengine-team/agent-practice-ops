"""Read-only sign-in probe that runs on one host and prints one flat JSON object.

Standard library only, apart from ``probe_cli``: ``matrix`` sends both sources
as one ``python3 -c`` over an existing SSH master. It never refreshes, logs in or writes. Credential files
are parsed in memory; only presence flags, expiry strings and fixed status words
leave this process.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from agent_ops.auth_status.probe_cli import (
    Fields,
    Obj,
    claude,
    codex,
    loads_obj,
    plain,
    read_json,
    run_quiet,
)

FIELDS = (
    "codex",
    "claude",
    "claude_expires",
    "agy",
    "agy_access",
    "agy_refresh",
    "agy_expiry",
    "grok",
    "grok_key",
    "grok_refresh",
    "grok_expires",
)
_LOCKED = (
    "--session",
    "--dest",
    "org.freedesktop.secrets",
    "--object-path",
    "/org/freedesktop/secrets/aliases/default",
    "--method",
    "org.freedesktop.DBus.Properties.Get",
    "org.freedesktop.Secret.Collection",
    "Locked",
)


def _keyring_unlocked() -> bool:
    if shutil.which("gdbus") is None or shutil.which("secret-tool") is None:
        return False
    done = run_quiet(["gdbus", "call", *_LOCKED])
    return done is not None and done.returncode == 0 and "false" in done.stdout


def _keyring_token() -> Obj | None:
    if not _keyring_unlocked():
        return None
    args = ["secret-tool", "lookup", "service", "gemini", "username", "antigravity"]
    done = run_quiet(args)
    if done is None or done.returncode != 0:
        return None
    return loads_obj(done.stdout)


def _agy_fields(raw: Obj) -> Fields:
    inner = raw.get("token")
    token = inner if isinstance(inner, Obj) else raw
    return {
        "agy_access": bool(token.get("access_token")),
        "agy_refresh": bool(token.get("refresh_token")),
        "agy_expiry": plain(token.get("expiry")),
    }


def antigravity(home: Path) -> Fields:
    """Antigravity token presence and expiry, from an unlocked keyring or the file."""
    if shutil.which("agy") is None:
        return {"agy": "absent"}
    raw = _keyring_token()
    source = "keyring"
    if raw is None:
        source = "file"
        path = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        if not path.exists():
            return {"agy": "none"}
        raw = read_json(path)
    if raw is None:
        return {"agy": "error"}
    return {"agy": source, **_agy_fields(raw)}


def _grok_issuer(grok_home: Path) -> str | None:
    try:
        import tomllib
    except ImportError:
        return None
    try:
        text = (grok_home / "config.toml").read_text(encoding="utf-8")
        config = loads_obj(json.dumps(tomllib.loads(text), default=str))
    except (OSError, ValueError):
        return None
    section = None if config is None else config.get("grok_com_config")
    oidc = section.get("oidc") if isinstance(section, Obj) else None
    issuer = oidc.get("issuer") if isinstance(oidc, Obj) else None
    return issuer if isinstance(issuer, str) and issuer else None


def _grok_entry(entries: list[Obj], issuer: str | None) -> Obj | None:
    if len(entries) == 1:
        return entries[0]
    hits = [e for e in entries if issuer is not None and e.get("oidc_issuer") == issuer]
    return hits[0] if len(hits) == 1 else None


def grok(home: Path) -> Fields:
    """The selected Grok ``auth.json`` entry's key, refresh and expiry presence."""
    named = os.environ.get("GROK_HOME")
    grok_home = Path(named) if named else home / ".grok"
    if shutil.which("grok") is None:
        return {"grok": "absent"}
    path = grok_home / "auth.json"
    if not path.exists():
        return {"grok": "none"}
    raw = read_json(path)
    if raw is None:
        return {"grok": "error"}
    entries = [v for v in raw.values() if isinstance(v, Obj)]
    if not entries:
        return {"grok": "none"}
    entry = _grok_entry(entries, _grok_issuer(grok_home))
    if entry is None:
        return {"grok": "several"}
    return {
        "grok": "found",
        "grok_key": bool(entry.get("key")),
        "grok_refresh": bool(entry.get("refresh_token")),
        "grok_expires": plain(entry.get("expires_at")),
    }


def collect(home: Path | None = None) -> Fields:
    """Every provider's plain fields for this host, as one flat dict."""
    base = home or Path.home()
    found = {**codex(), **claude(), **antigravity(base), **grok(base)}
    return {key: found.get(key) for key in FIELDS}


if __name__ == "__main__":
    print(json.dumps(collect()))
