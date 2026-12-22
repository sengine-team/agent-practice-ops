"""Parse one ``[[offload]]`` table into an ``OffloadHost``."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.offload_host import OffloadHost


def resolve_named_host(machine: str, hosts: Sequence[OffloadHost]) -> OffloadHost:
    """Resolve a configured name or a unique SSH host alias."""
    for host in hosts:
        if host.name == machine:
            return host
    aliases = [host for host in hosts if host.ssh_host == machine]
    if len(aliases) == 1:
        return aliases[0]
    known = ", ".join(f"{host.name} ({host.ssh_host})" for host in hosts)
    problem = "ambiguous offload alias" if aliases else "unknown offload host"
    raise ValueError(
        f"{problem} {machine!r}. Known hosts and SSH aliases: {known or 'none'}"
    )


def parse_host(raw: object) -> OffloadHost:
    """Build one host from a TOML table."""
    from agent_ops.offload_host import OffloadHost

    if not _is_object_map(raw):
        raise TypeError("each [[offload]] entry must be a table")
    table = raw
    name = _req_str(table, "name")
    if name in {"local", "auto", "offload"}:
        raise ValueError(f"offload host name {name!r} is reserved")
    return OffloadHost(
        name=name,
        ssh_host=_req_str(table, "ssh_host"),
        enabled=_bool(table.get("enabled"), True),
        herdr_machine=_opt_str(table.get("herdr_machine")),
        cpu_cores=_opt_int(table.get("cpu_cores")),
        ram_gb=_opt_int(table.get("ram_gb")),
        has_gpu=_bool(table.get("has_gpu"), False),
        gpu_vram_gb=_opt_int(table.get("gpu_vram_gb")),
        max_cpu_pct=_int(table.get("max_cpu_pct"), 100),
        max_ram_pct=_int(table.get("max_ram_pct"), 100),
        max_gpu_pct=_opt_int(table.get("max_gpu_pct")),
        workload_classes=_str_list(table.get("workload_classes")),
        max_concurrent_workers=_opt_int(table.get("max_concurrent_workers")),
        repo_root=_opt_str(table.get("repo_root")),
        workspace_root=_opt_str(table.get("workspace_root")),
        workspace_retention_hours=_int(table.get("workspace_retention_hours"), 24),
        workspace_max_gb=_opt_int(table.get("workspace_max_gb")),
        keep_warm_repos=_bool(table.get("keep_warm_repos"), True),
        sync_on_dispatch=_bool(table.get("sync_on_dispatch"), True),
    )


def _is_object_map(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _req_str(table: Mapping[str, object], key: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"offload host missing {key}")
    return value.strip()


def _opt_str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise TypeError("offload boolean field has the wrong type")


def _int(value: object, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("offload integer field has the wrong type")
    return value


def _opt_int(value: object) -> int | None:
    if value is None:
        return None
    return _int(value, 0)


def _str_list(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not is_list(value):
        raise TypeError("workload_classes must be a list of strings")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise TypeError("workload_classes must be a list of strings")
        items.append(item.strip())
    return tuple(items)
