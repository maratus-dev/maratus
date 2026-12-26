"""A PostgreSQL endpoint over a model, for BI tools (Power BI, Tableau, Excel, Superset, Metabase, Grafana, psql): the
model is one table whose columns are its dimensions, calendar keys and measures; a tool's SELECT ... GROUP BY becomes a
request, so a report asks the engine at every refresh, as Cube's SQL API does (`docs/design/pgwire.md`).

    python -m maratus serve model.yaml shop.duckdb --port 15432
    psql "host=127.0.0.1 port=15432 dbname=shop user=me" -c "SELECT country, MEASURE(revenue) FROM shop GROUP BY 1"

Only the standard library and sqlglot: asyncio for the server, sqlite3 for the catalog tools read. Bound to 127.0.0.1;
another address needs `allow_remote` and a password (there is no TLS: on a network, put it behind a tunnel). What one
client may take (connections, seconds, bytes, a catalog query's time) is bounded by `Limits`.
"""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from .. import Engine
from .answer import Responder
from .limits import Limits
from .server import Access, Endpoint, loopback
from .table import Table, model_table

__all__ = ["Access", "Limits", "Running", "Table", "model_table", "serve", "start"]


def _check(host: str, access: Access, allow_remote: bool) -> None:
    if loopback(host):
        return
    if not allow_remote:
        raise ValueError(f"the endpoint would listen on {host!r}, which other machines reach: pass allow_remote (--allow-remote) to mean it")
    if access.password is None:
        raise ValueError(f"the endpoint would listen on {host!r}, which other machines reach: give it a password (--password-env)")


async def _server(engine: Engine, host: str, port: int, access: Access, defaults: dict[str, Any] | None, table: Table | None,
                  limits: Limits, pool: ThreadPoolExecutor) -> asyncio.Server:
    shown = table if table is not None else await asyncio.to_thread(model_table, engine)
    endpoint = Endpoint(Responder(engine, shown, defaults, limits), access, limits, pool)
    return await asyncio.start_server(endpoint.handle, host, port)


def _pool(limits: Limits) -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=limits.connections, thread_name_prefix="pgwire")


def serve(engine: Engine, host: str = "127.0.0.1", port: int = 15432, password: str | None = None, user: str | None = None,
          allow_remote: bool = False, defaults: dict[str, Any] | None = None, ready: Any = None, limits: Limits | None = None) -> None:
    """Serve the engine's model until interrupted. `defaults`: keys added to every request (`{"as_of": "2026-03-31"}`).
    `ready`: called with the port once the server listens. `limits`: what one client may take (Limits' defaults)."""
    access = Access(password, user)
    _check(host, access, allow_remote)
    limits = limits or Limits()
    pool = _pool(limits)

    async def main() -> None:
        srv = await _server(engine, host, port, access, defaults, None, limits, pool)
        if ready is not None:
            ready(srv.sockets[0].getsockname()[1])
        async with srv:
            await srv.serve_forever()
    try:
        asyncio.run(main())
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


@dataclass
class Running:
    """A server started in a thread of its own (tests, a notebook): its port, and stop()."""
    port: int
    loop: asyncio.AbstractEventLoop
    server: asyncio.Server
    thread: threading.Thread
    pool: ThreadPoolExecutor

    def stop(self) -> None:
        async def close() -> None:
            self.server.close()
            if hasattr(self.server, "close_clients"):         # Python 3.13: the connections still open end too
                self.server.close_clients()
            await self.server.wait_closed()
        asyncio.run_coroutine_threadsafe(close(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)
        self.pool.shutdown(wait=False, cancel_futures=True)


def start(engine: Engine, host: str = "127.0.0.1", port: int = 0, password: str | None = None, user: str | None = None,
          allow_remote: bool = False, defaults: dict[str, Any] | None = None, table: Table | None = None, limits: Limits | None = None) -> Running:
    """Start the endpoint in a background thread (port 0: a free one) and return once it listens."""
    access = Access(password, user)
    _check(host, access, allow_remote)
    limits = limits or Limits()
    pool = _pool(limits)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="pgwire", daemon=True)
    thread.start()
    srv = asyncio.run_coroutine_threadsafe(_server(engine, host, port, access, defaults, table, limits, pool), loop).result(120)
    return Running(srv.sockets[0].getsockname()[1], loop, srv, thread, pool)
