"""Launch the dashboard's loopback WSGI server."""

from __future__ import annotations

import fcntl
import sqlite3
import sys
import time
from importlib import import_module
from pathlib import Path
from threading import Event, Thread
from typing import TYPE_CHECKING, Protocol, cast
from urllib.parse import urlsplit

from agent_ops.dashboard_http_actions import ActionGateway
from agent_ops.dashboard_http_app import HOST_HEADER
from agent_ops.dashboard_http_app import Access as Access
from agent_ops.dashboard_http_app import DashboardApplication as DashboardApplication
from agent_ops.dashboard_index import (
    DashboardIndex,
    DashboardIndexError,
    UsageCollector,
    load_rates,
)
from agent_ops.dashboard_snapshot import DashboardSnapshot, collect, dashboard_root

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


def _serve_command(args: argparse.Namespace) -> int:
    port = int(args.port)
    hosts = {f"127.0.0.1:{port}"}
    try:
        adapter = _waitress_adapter()
        if not 1 <= port <= 65535:
            raise ValueError("invalid dashboard port")
        if args.origin:
            hosts.add(_proxy_host(str(args.origin)))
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
                origin = str(args.origin) if args.origin else f"http://127.0.0.1:{port}"
                actions: ActionGateway | None
                if args.actions:
                    from agent_ops.dashboard_actions import (
                        ActionStatus,
                        LiveStores,
                        Receipt,
                        apply,
                        lookup,
                    )

                    stores = LiveStores(root)

                    def commit(payload: object, now: float) -> Receipt:
                        return apply(stores, payload, actor="owner", now=now)

                    def status(request_id: object) -> ActionStatus:
                        return lookup(stores, request_id, actor="owner")

                    actions = ActionGateway(commit, status, stores.detail, origin)
                else:
                    stores = None
                    actions = None
                application = DashboardApplication(
                    snapshot.read,
                    access,
                    assets=assets,
                )
                if actions is not None:
                    application.set_actions(actions)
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


def register(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument(
        "--port", type=int, default=8765, help="loopback port (default: 8765)"
    )
    _ = parser.add_argument(
        "--origin", help="exact HTTPS origin of the private reverse proxy"
    )
    _ = parser.add_argument(
        "--rates", type=Path, help="local dashboard JSON model rates"
    )
    _ = parser.add_argument(
        "--actions", action="store_true", help="enable owner dashboard actions"
    )
    parser.set_defaults(dashboard_handler=_serve_command)
