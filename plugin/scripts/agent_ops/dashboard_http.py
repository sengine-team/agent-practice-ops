"""Launch the dashboard's loopback WSGI server."""

from __future__ import annotations

import fcntl
import sqlite3
import sys
import time
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from threading import Event, Thread
from typing import TYPE_CHECKING, Protocol, cast
from urllib.parse import urlsplit

from agent_ops.dashboard_http_actions import ActionGateway
from agent_ops.dashboard_http_app import HOST_HEADER
from agent_ops.dashboard_http_app import Access as Access
from agent_ops.dashboard_http_app import DashboardApplication as DashboardApplication
from agent_ops.dashboard_http_identity import ServeIdentity as ServeIdentity
from agent_ops.dashboard_http_identity import configured_origin, dashboard_settings
from agent_ops.dashboard_index import (
    DashboardIndex,
    DashboardIndexError,
    UsageCollector,
    load_rates,
)
from agent_ops.dashboard_snapshot import (
    DashboardSnapshot,
    collect,
    dashboard_root,
    refresh_decisions,
)

if TYPE_CHECKING:
    import argparse

    from agent_ops.dashboard_http_app import Application


class Server(Protocol):
    def __call__(self, application: Application, *, host: str, port: int) -> None: ...


COLLECT_INTERVAL_SECONDS = 30


def serve(application: Application, server: Server, *, port: int = 8765) -> None:
    """Pass the WSGI application to the runtime adapter on IPv4 loopback."""
    if not 1 <= port <= 65535:
        raise ValueError("invalid dashboard port")
    server(application, host="127.0.0.1", port=port)


class WaitressUnavailable(RuntimeError):
    """The selected interpreter cannot run the optional server."""


class _WaitressServe(Protocol):
    def __call__(self, application: Application, **options: int | str) -> object: ...


def _waitress_adapter() -> Server:
    try:
        module = import_module("waitress")
    except ModuleNotFoundError as exc:
        if exc.name != "waitress":
            raise
        raise WaitressUnavailable(
            "Dashboard serve requires Waitress in the Agent Ops Python environment. "
            "From the checkout, use uv run --extra dashboard plugin/scripts/agent-ops dashboard serve."
        ) from exc
    entry: object = getattr(module, "serve", None)
    if not callable(entry):
        raise WaitressUnavailable(
            "The installed Waitress package has no serve entry point"
        )
    run = cast("_WaitressServe", entry)

    def adapter(application: Application, *, host: str, port: int) -> None:
        _ = run(
            application,
            host=host,
            port=port,
            threads=4,
            connection_limit=32,
            backlog=32,
            channel_timeout=15,
            cleanup_interval=5,
            max_request_header_size=8192,
            max_request_body_size=8192,
        )

    return adapter


def _proxy_host(origin: str) -> str:
    parsed = urlsplit(origin)
    if (
        not HOST_HEADER.fullmatch(parsed.netloc)
        or parsed.scheme != "https"
        or origin != f"https://{parsed.netloc}"
        or parsed.port == 0
    ):
        raise ValueError("Dashboard proxy origin must be an exact HTTPS origin")
    return parsed.netloc


def _collect_loop(
    snapshot: DashboardSnapshot, usage: UsageCollector, root: Path, stop: Event
) -> None:
    while not stop.is_set():
        now = time.time()
        collect(snapshot, root, now)
        try:
            usage.refresh(now)
        except (OSError, sqlite3.Error):
            snapshot.fail("usage", "unavailable")
        except (ValueError, OverflowError, DashboardIndexError):
            snapshot.fail("usage", "corrupt")
        else:
            snapshot.observe("usage", {}, time.time())
        _ = stop.wait(COLLECT_INTERVAL_SECONDS)


def _actions(
    root: Path,
    origin: str,
    snapshot: DashboardSnapshot,
    *,
    allowed_origins: frozenset[str] = frozenset(),
) -> ActionGateway:
    from agent_ops.dashboard_actions import (
        ActionStatus,
        LiveStores,
        Receipt,
        apply,
        lookup,
    )

    stores = LiveStores(root)

    def commit(payload: object, now: float) -> Receipt:
        receipt = apply(stores, payload, actor="owner", now=now)
        if receipt.kind.startswith("decision."):
            refresh_decisions(snapshot, time.time())
        return receipt

    def status(request_id: object) -> ActionStatus:
        return lookup(stores, request_id, actor="owner")

    return ActionGateway(
        commit, status, stores.detail, origin, allowed_origins=allowed_origins
    )


def _short_proxy_host(netloc: str) -> str | None:
    host, sep, port = netloc.partition(":")
    if "." not in host or host.replace(".", "").isdigit():
        return None
    return f"{host.split('.', 1)[0]}{sep}{port}"


def _extra_hosts(path: Path) -> tuple[str, ...]:
    raw: object = (
        dashboard_settings(path).get("extra_hosts", ()) if path.is_file() else ()
    )
    if not isinstance(raw, list | tuple):
        raise ValueError("Set dashboard.extra_hosts to a list of exact Host values")
    entries = cast("list[object] | tuple[object, ...]", raw)
    result: list[str] = []
    for item in entries:
        if not isinstance(item, str):
            raise ValueError("Set dashboard.extra_hosts to a list of exact Host values")
        result.append(_proxy_host(f"https://{item}"))
    return tuple(result)


def _proxy(
    args: argparse.Namespace,
) -> tuple[str, frozenset[str], ServeIdentity | None]:
    """The reverse proxy origin, allowed proxy hosts, and caller identity."""
    config = Path(args.dashboard_config)
    origin = str(args.origin or configured_origin(config))
    extra_hosts = _extra_hosts(config)
    hosts: set[str] = set(extra_hosts)
    if origin:
        primary = _proxy_host(origin)
        hosts.add(primary)
        if short := _short_proxy_host(primary):
            hosts.add(short)
    if not getattr(args, "serve_socket", False):
        return origin, frozenset(hosts), None
    if not origin:
        raise ValueError("--serve-socket requires --origin or dashboard.origin")
    identity = ServeIdentity.load(config, origin, extra_hosts=hosts)
    return origin, identity.hosts, identity


def _serve_command(args: argparse.Namespace) -> int:
    port = int(args.port)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    try:
        adapter = _waitress_adapter()
        if not 1 <= port <= 65535:
            raise ValueError("invalid dashboard port")
        origin, allowed_proxy_hosts, identity = _proxy(args)
        hosts.update(allowed_proxy_hosts)
        assets = Path(__file__).resolve().parents[2] / "dashboard_web"
        if not (assets / "index.html").is_file():
            raise OSError("Dashboard browser assets are missing")
        rates = load_rates(args.rates)
        root = dashboard_root()
        root.mkdir(parents=True, exist_ok=True)
        with (root / "dashboard.lock").open("a", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise OSError(
                    "A dashboard server is already running for this state directory"
                ) from exc
            with DashboardIndex(root / "dashboard.sqlite3", rate_book=rates) as index:
                usage = UsageCollector(index, root)
                snapshot = DashboardSnapshot(usage.read)
                access = Access.generate(frozenset(hosts))
                local = f"http://127.0.0.1:{port}"
                allowed_origins = frozenset(
                    f"https://{host}" for host in allowed_proxy_hosts
                )
                actions = (
                    _actions(
                        root, origin or local, snapshot, allowed_origins=allowed_origins
                    )
                    if args.actions
                    else None
                )
                application = DashboardApplication(
                    snapshot.read,
                    access,
                    assets=assets,
                )
                if actions is not None:
                    application.set_actions(actions)
                socket_app = None
                if identity:
                    socket_app = DashboardApplication(
                        snapshot.read, identity, assets=assets
                    )
                    if actions:
                        socket_app.set_actions(replace(actions, require_origin=True))
                stop = Event()
                worker = Thread(
                    target=_collect_loop, args=(snapshot, usage, root, stop)
                )
                worker.start()
                try:
                    print(
                        f"Dashboard at http://127.0.0.1:{port}\nDashboard token: {access.token}",
                        file=sys.stderr,
                        flush=True,
                    )
                    # Windows has no Unix socket server; loading this earlier breaks --help.
                    from agent_ops import dashboard_http_socket

                    with dashboard_http_socket.listener(socket_app):
                        serve(application, adapter, port=port)
                finally:
                    stop.set()
                    worker.join()
    except (OSError, ValueError, sqlite3.Error, WaitressUnavailable) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


def register(parser: argparse.ArgumentParser, *, config_file: Path) -> None:
    _ = parser.add_argument(
        "--port", type=int, default=8765, help="loopback port (default: 8765)"
    )
    _ = parser.add_argument(
        "--origin",
        help="exact HTTPS origin of the private reverse proxy (default: dashboard.origin)",
    )
    _ = parser.add_argument(
        "--rates", type=Path, help="local dashboard JSON model rates"
    )
    _ = parser.add_argument(
        "--actions", action="store_true", help="enable owner dashboard actions"
    )
    _ = parser.add_argument(
        "--serve-socket",
        action="store_true",
        help="also serve the configured operator on a root-peer Unix socket",
    )
    parser.set_defaults(dashboard_handler=_serve_command, dashboard_config=config_file)
