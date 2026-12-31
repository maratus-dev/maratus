"""A DuckDB database held by a server (DuckDB 2.0's Quack protocol, docs/databases.md, "One DuckDB for several"): an engine takes its address,
`quack:localhost:9494`, where it takes the path of a file.

Each statement goes to the server whole and its rows come back, by DuckDB's `CONNECT`. Attaching alone is not enough: DuckDB then runs in the client what it
does not hand over, and refuses a statement that reads several of the server's tables so. `CONNECT` belongs to one cursor, and the engine takes a new cursor
for each statement, so a connection routed by its caller loses its way: `Served` routes every cursor it gives.
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCHEME = "quack:"
NAME = "served"          # of the server among the client's databases; no statement of the engine says it


class Served:
    """What the engine asks of a DuckDB connection, over a server. Each thread has a client of its own, made at its first statement and gone with the thread:
    the cursors of one client are one session of the server, where a second statement ends the first ("superseded by a new query")."""

    def __init__(self, client: Callable[[], Any]) -> None:
        self._make, self._own = client, threading.local()

    def cursor(self) -> Any:
        if (client := getattr(self._own, "client", None)) is None:
            client = self._own.client = self._make()
        cur = client.cursor()
        cur.execute(f"CONNECT {NAME}")
        return cur

    def execute(self, sql: str) -> Any:
        return self.cursor().execute(sql)

    def close(self) -> None:
        """This thread's client; asked again, the thread has a new one."""
        if (client := getattr(self._own, "client", None)) is not None:
            self._own.client = None
            client.close()


def served(address: str, token: str | None = None) -> Served:
    """The server at `quack:HOST[:PORT]`. `token`: the server's; without one DuckDB takes it from its own secrets (`CREATE PERSISTENT SECRET (TYPE quack, ...)`,
    the one `duckdb -serve` leaves on its machine among them), so that it is on no command line. A server that is not there or refuses is DuckDB's IOException."""
    import duckdb
    if int(duckdb.__version__.split(".")[0]) < 2:
        raise duckdb.IOException(f"{address}: a DuckDB server is asked from DuckDB 2.0 or later, and {duckdb.__version__} is installed here: pip install --upgrade duckdb")

    def client() -> Any:
        con = duckdb.connect()
        try:
            con.execute(f"ATTACH {_text(address)} AS {NAME}" + ("" if token is None else f" (TOKEN {_text(token)})"))
        except duckdb.Error as e:
            con.close()
            why = str(e).splitlines()[0]
            if "authentication token" in why:
                why += f". Keep the server's token in DuckDB once: CREATE PERSISTENT SECRET (TYPE quack, TOKEN '...', SCOPE '{address}')"
            raise duckdb.IOException(f"{address}: {why}") from None
        return con
    out = Served(client)
    out.execute("SELECT 1").fetchall()                  # said here, and not by the first question
    return out


def opened(con: str | Path, read_only: bool = True) -> Any:
    """The database a caller named by a text: a DuckDB file, opened read-only unless told, or a server's address (what may be written there the server decides)."""
    import duckdb
    return served(str(con)) if str(con).startswith(SCHEME) else duckdb.connect(str(con), read_only=read_only)


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
