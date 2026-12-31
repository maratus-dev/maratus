"""A DuckDB database behind a server (quack.py): the shop served on localhost by this process, the same requests asked over it and beside it."""
from __future__ import annotations

import math
import re
import socket
import threading
import warnings

import duckdb
import numpy as np
import pytest
import yaml
from conftest import DATA, MODEL

from maratus import Engine, build
from maratus.__main__ import main
from maratus.quack import served

TOKEN = "of-the-tests"
AS_OF = "2026-03-20"
REQUESTS = [{"measures": ["revenue@D7", "arpu@D30@no_whales"], "by": ["cohort_month"]},                              # facts, cohorts and a trim: several reads of a table
            {"measures": ["revenue", "revenue@relative_change(-1, month)"], "by": ["country", "month"]},
            {"measures": ["mrr", "purchase.viewed", "purchase.bought"], "by": ["month"]},
            {"measures": ["revenue"], "by": ["country"], "filters": {"country": ["DE", "Atlantis"]}}]


@pytest.fixture(scope="module")
def address():
    if int(duckdb.__version__.split(".")[0]) < 2:
        pytest.skip("CONNECT is DuckDB 2.0's")
    con = duckdb.connect()
    try:
        con.execute("INSTALL httpfs; INSTALL quack; LOAD quack")
    except duckdb.Error as e:
        pytest.skip(f"the DuckDB extension quack cannot be installed or loaded here ({e})")
    con.execute(DATA)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        at = f"quack:localhost:{s.getsockname()[1]}"
    con.execute(f"CALL quack_serve('{at}', token = '{TOKEN}')")
    yield at
    con.execute(f"CALL quack_stop('{at}')")


@pytest.fixture(scope="module")
def beside():
    con = duckdb.connect()
    con.execute(DATA)
    return Engine.from_file(MODEL, con=con)


@pytest.fixture(scope="module")
def over(address):
    return Engine.from_file(MODEL, con=served(address, TOKEN))


def equal(got, want) -> bool:
    return len(got) == len(want) and all(g == w or isinstance(g, float) and math.isclose(g, w, rel_tol=1e-9) for a, b in zip(got, want) for g, w in zip(a, b, strict=True))


@pytest.mark.parametrize("request_", REQUESTS, ids=lambda r: r["measures"][-1])
def test_an_answer_over_a_server_is_the_one_beside_it(over, beside, request_):
    """Rows and notes. Without CONNECT the first two are refused by DuckDB: several of the server's tables read by one statement in the client."""
    got, want = over.run({**request_, "as_of": AS_OF}), beside.run({**request_, "as_of": AS_OF})
    assert equal(got.rows, want.rows) and len(want.rows) > 0
    assert [str(n) for n in got.notes] == [str(n) for n in want.notes]


def test_the_controls_and_the_check_hold(over):
    assert over.reconcile().ok and over.check().ok


def test_threads_ask_one_engine_at_once(over, beside):
    """Cursors of one client are one session of the server, where a second statement ends the first: eight threads got seven errors."""
    request = {"measures": ["revenue", "buyers"], "by": ["country"], "as_of": AS_OF}
    want, said = beside.run(request).rows, []

    def ask() -> None:
        for _ in range(4):
            try:
                said.append(equal(over.run(request).rows, want))
            except Exception as e:  # noqa: BLE001 — what a thread met is told below
                said.append(str(e))
    threads = [threading.Thread(target=ask) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert said == [True] * 24


@pytest.mark.parametrize("kind", ["df", "pl", "arrow", "numpy"])
def test_columnar_answers(over, beside, kind):
    """DuckDB gives no relation and no Arrow over a server: the answer is built from its rows (an empty value of numpy is None there, not masked)."""
    request = {"measures": ["orders"], "by": ["country"], "as_of": AS_OF}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        got, want = getattr(over, kind)(request), getattr(beside, kind)(request)
    assert type(got) is type(want)
    values = [[None if x is np.ma.masked else x for c in ("country", "orders") for x in (d[c].to_pylist() if kind == "arrow" else list(d[c]))] for d in (got, want)]
    assert values[0] == values[1] and len(values[0]) == 8


def test_a_table_is_made_on_the_server(address):
    """materialize writes where the server lets it, with the notes in the comment."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["saved"] = {"by_month": {"request": {"measures": ["revenue"], "by": ["month"], "as_of": AS_OF}, "as": "table"}}
    con = served(address, TOKEN)
    assert Engine(build(raw), con=con).materialize()[0] == f"table by_month: as of {AS_OF}"
    assert con.execute("SELECT count(*) FROM by_month").fetchall() == con.execute(f"SELECT count(DISTINCT date_trunc('month', order_date)) FROM orders WHERE order_date <= DATE '{AS_OF}'").fetchall()
    assert con.execute("SELECT comment FROM duckdb_tables() WHERE table_name = 'by_month'").fetchall()[0][0] is not None
    con.execute("DROP TABLE by_month")


def test_what_is_wrong_with_a_server_is_one_line(address, monkeypatch, tmp_path, capsys):
    with pytest.raises(duckdb.IOException, match=re.escape(f"{address}: ") + ".*Authentication failed"):
        served(address, "of-somebody-else")
    connect = duckdb.connect
    monkeypatch.setattr(duckdb, "connect", lambda: connect(config={"secret_directory": str(tmp_path)}))          # the secrets of whoever runs the tests are not read
    assert main(["check", str(MODEL), address]) == 2
    said = capsys.readouterr().err
    assert len(said.splitlines()) == 1 and "CREATE PERSISTENT SECRET (TYPE quack" in said and address in said
    monkeypatch.setattr(duckdb, "__version__", "1.5.6")
    with pytest.raises(duckdb.IOException, match="from DuckDB 2.0 or later, and 1.5.6 is installed"):
        served(address, TOKEN)
