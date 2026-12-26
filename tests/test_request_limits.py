"""A hostile caller, before any database: what a request may hold, and how much of it. Every attack here is refused with a
QueryError (BAD_VALUE, BAD_FORMULA, ...) that says why, before anything is compiled to the end or run: no other
exception, no statement that names what the request named, no minutes of compiling. The limits are in limits.py and
docs/reference.md; docs/design/security.md says how each was found and measured."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import time

import pytest
from conftest import MODEL, in_time
from hypothesis import given, settings
from hypothesis import strategies as st

from maratus import Engine, QueryError, compile_query
from maratus.limits import MAX_DEPTH, MAX_MEASURES, MAX_NESTING, MAX_REFERENCES, MAX_TEXT, MAX_TOKENS, MAX_VALUES, shallow
from maratus.nearest import nearest
from maratus.request import REQUEST_KEYS

A = {"as_of": "2026-03-01"}


def nested(depth: int, inner: str = "revenue") -> str:
    for _ in range(depth):
        inner = f"({inner} + 1)"
    return inner


def joined(depth: int) -> dict:
    w: dict = {"country": "DE"}
    for _ in range(depth):
        w = {"or": [w, {"status": "paid"}]}
    return w


def doubling(steps: int) -> dict[str, str]:
    """f1 = f0 + f0, f2 = f1 + f1, ...: the last reads 2^steps measures written out."""
    return {"f0": "revenue", **{f"f{i}": f"f{i - 1} + f{i - 1}" for i in range(1, steps + 1)}}


REFUSED = [
    # values that are not literals: NaN and the infinities were written as the SQL names nan and inf
    ({"filters": {"country": [float("nan")]}}, "must be finite"),
    ({"filters": {"country": {"gt": float("inf")}}}, "must be finite"),
    ({"filters": {"or": [{"country": float("-inf")}, {"status": "paid"}]}}, "must be finite"),
    ({"by": ["country"], "having": {"revenue": {"lt": float("nan")}}}, "must be finite"),
    ({"filters": {"country": [10 ** 40]}}, "at most 38 digits"),
    ({"filters": {"country": [10 ** 5000]}}, "at most 38 digits"),
    # texts no database holds, or one does not
    ({"filters": {"country": ["D\x00E"]}}, "NUL"),
    ({"filters": {"country": ["\ud800"]}}, "lone surrogate"),
    ({"filters": {"country": ["x" * (MAX_TEXT + 1)]}}, "at most 4,000 bytes"),
    ({"filters": {"country": {"starts_with": "\u0436" * (MAX_TEXT // 2 + 1)}}}, "at most 4,000 bytes"),
    ({"filters": {"and": [{"country": {"not": ["y" * 10 ** 6]}}]}}, "at most 4,000 bytes"),
    # keys of a request that are not names
    ({"by": [["country"]]}, "by: expected a list of distinct dimensions"),
    ({"by": [{"country": 1}]}, "by: expected a list of distinct dimensions"),
    ({"by": ["country\"; DROP TABLE orders; --"]}, "unknown dimension"),
    ({"by": ["country"], "sort": ["revenue; DROP TABLE orders", "asc"]}, "sort"),
    ({"by": ["country"], "sort": ["revenue", "asc; DROP TABLE orders"]}, "sort"),
    ({"by": ["country"], "having": {"revenue) OR (1=1": {"gt": 0}}}, "unknown measure"),
    ({"by": ["country"], "subtotals": ["country'--"]}, "subtotals"),
    ({"anchor": "first_order' OR '1'='1"}, "anchor"),
    ({"sample": "0.5"}, "sample"),
    ({"sample": float("nan")}, "sample"),
    ({"limit": 1e3}, "limit"),
    ({"snapshot": "1; DROP"}, "snapshot"),
    ({"as_of": "2026-03-01'; DROP TABLE orders; --"}, "as_of: expected a date"),
    ({"period": ["2026-01-01", "2026-02-01' OR '1'='1"]}, "period: expected two dates"),
    ({"period": "last 3 months; DROP TABLE orders"}, "period: expected two dates, or a period"),
    ({"cohort": ["2026-01-01 --", "2026-02-01"]}, "cohort: expected two dates"),
    # dates past Python's (years 1 to 9999) once the engine counts from them: OverflowError and ValueError before
    ({"measures": ["revenue@D7"], "as_of": "0001-01-01"}, "outside the years 1 to 9999"),
    ({"measures": ["revenue@before(0001-01-01)"]}, "outside the years 1 to 9999"),
    ({"measures": ["revenue"], "by": ["week"], "period": ["9999-12-01", "9999-12-31"], "as_of": "9999-12-31"}, "outside the years 1 to 9999"),
    ({"measures": ["revenue@shift(-1, period)"], "period": ["0001-01-01", "0001-01-31"], "as_of": "0001-02-01"}, "outside the years 1 to 9999"),
    ({"period": "last 9999 years", "as_of": "2026-03-01"}, "outside the years 1 to 9999"),
    # references with modifiers whose arguments try to carry SQL
    ({"measures": ["revenue@before('2026-01-01')"]}, "not quoted text"),
    ({"measures": ["revenue@before(2026-01-01) OR 1=1"]}, "unknown measure"),
    ({"measures": ["revenue@total(country; DROP TABLE orders)"]}, "dimension names"),
    ({"measures": ["revenue@shift(-1, month); --"]}, "unknown measure"),
    ({"measures": ["revenue@anchor(x' OR)"]}, "anchor|unknown modifier"),
    ({"measures": ["revenue@life(0, 6) --"]}, "unknown measure"),
    ({"measures": ["revenue@\"paid\""]}, "unknown measure"),
]


@pytest.mark.parametrize("request_, message", REFUSED)
def test_a_hostile_request_is_refused_with_a_query_error(engine, request_, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["revenue"], **A, **request_})


@pytest.mark.parametrize("formula", [
    "(SELECT sum(amount) FROM orders)", "revenue + (SELECT 1)", "EXISTS (SELECT 1)", "revenue IN (SELECT 1)",
    "revenue -- a comment", "revenue /* a comment */", "revenue; SELECT 1",
    "revenue::INTEGER", "CAST(revenue AS INTEGER)", "TRY_CAST(revenue AS INTEGER)", "revenue COLLATE nocase",
    "\"revenue\"", "`revenue`", "[revenue]", "orders.amount", "amount", "revenue.amount",
    "log(revenue)", "pg_sleep(10)", "sleep(3)", "read_csv('x')", "getvariable('x')", "current_setting('x')", "now()", "current_date",
    "revenue || 'x'", "'x'", "$$x$$", "E'x'", "N'x'", "q'[x]'", "U&'x'", "x'41'", "DATE '2026-01-01'", "INTERVAL 1 DAY",
    "revenue LIKE 'a%'", "revenue SIMILAR TO 'a'", "[1, 2]", "{'a': 1}", "revenue[1]", "x -> x", "?", "$1", ":x", "@x",
    "revenue@before('2026-01-01')", "revenue@total(country, 'x')", "revenue AT TIME ZONE 'UTC'",
    "list_transform([1], x -> x)", "rank() OVER ()", "sum(revenue)", "count(*)",
])
def test_a_formula_holds_only_measures_numbers_and_the_listed_functions(engine, formula):
    """Each refused with BAD_FORMULA (or as an unknown modifier): a formula of a request is rebuilt from the listed
    nodes only (request.FORMULA_NODES), never passed on as text."""
    with pytest.raises(QueryError) as e:
        engine.compile({"measures": ["f"], "formulas": {"f": formula}, **A})
    assert e.value.code in ("BAD_FORMULA", "UNKNOWN_MODIFIER", "BAD_VALUE"), (formula, e.value.code, str(e.value))


@pytest.mark.parametrize("name", ["a\"b", "a b", "\"x\"", "x;", "select", "\u0436", "1a", "a-b", "is_total", "revenue", ""])
def test_a_formula_s_name_is_a_plain_new_name(engine, name):
    with pytest.raises(QueryError):
        engine.compile({"measures": [name], "formulas": {name: "revenue * 2"}, **A})


LIMITS = [
    ({"measures": [f"f{i}" for i in range(MAX_MEASURES + 1)], "formulas": {f"f{i}": f"revenue * {i}" for i in range(MAX_MEASURES + 1)}},
     "at most 500 measures"),
    ({"filters": {"country": [f"c{i}" for i in range(MAX_VALUES // 2)], "or": [{"status": f"s{i}"} for i in range(MAX_VALUES // 2 + 1)]}},
     "at most 10,000 values"),
    ({"filters": joined(MAX_DEPTH + 1)}, "at most 32 levels"),
    ({"measures": ["g"], "formulas": {"g": nested(MAX_DEPTH + 1)}}, "parentheses at most 32 deep"),
    ({"measures": ["g"], "formulas": {"g": " + ".join(["revenue"] * (MAX_TOKENS // 2 + 1))}}, "at most 1,000 names"),
    ({"measures": ["g"], "formulas": {"g": "NOT " * 400 + "revenue > 1"}}, "nested too deep"),
    ({"measures": ["f11"], "formulas": doubling(11)}, "at most 1,000 measures once"),
    ({"measures": ["f33"], "formulas": {"f0": "revenue", **{f"f{i}": f"f{i - 1} + 1" for i in range(1, 34)}}}, "at most 32 deep"),
]


@pytest.mark.parametrize("request_, message", LIMITS)
def test_a_request_past_a_limit_is_refused_at_once(engine, request_, message):
    """Before the limits: 1 000 values past Oracle's IN list, an `or` or a formula 45 deep exhausted Python's stack
    (RecursionError), and the formulas that double compiled 1 s at 12 steps, 28 s at 16 and over 300 s at 20."""
    t = time.perf_counter()
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["revenue"], **A, **request_})
    assert time.perf_counter() - t < in_time(5)


def test_a_request_at_the_limits_compiles(engine):
    """Just within each limit: compiled, in seconds."""
    t = time.perf_counter()
    engine.compile({"measures": ["g", "f9"], "formulas": {"g": nested(MAX_DEPTH), **doubling(9)},
                    "filters": {"country": [f"c{i}" for i in range(MAX_VALUES - 2 * MAX_DEPTH)], "and": [joined(MAX_DEPTH - 1)]}, **A})
    assert 2 ** 9 <= MAX_REFERENCES
    assert time.perf_counter() - t < in_time(30)


JSON = st.recursive(st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=20) | st.sampled_from(
                        ["revenue", "orders", "country", "month", "paid", "2026-01-01", "last 3 months", "asc", "D7", "revenue@D7", "or", "and", "in"]),
                    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8) | st.sampled_from(["in", "not", "or", "and", "country", "revenue"]),
                                                                                    inner, max_size=4), max_leaves=12)
KEYS = ["measures", "by", "period", "cohort", "filters", "as_of", "sort", "limit", "totals", "subtotals", "fill", "guards", "min_group", "having",
        "formulas", "snapshot", "anchor", "sort_groups", "approximate", "sample"]


@settings(max_examples=300, deadline=None)
@given(st.dictionaries(st.sampled_from(KEYS), JSON, max_size=4))
def test_any_json_is_answered_or_refused_with_a_query_error(engine, body):
    """Whatever JSON a caller sends: a statement, or a QueryError; no TypeError, OverflowError or RecursionError."""
    try:
        engine.compile({"measures": ["revenue"], **A, **body})
    except QueryError:
        pass


def deep(kind: str, levels: int):
    value = "DE"
    for _ in range(levels):
        value = [value] if kind == "list" else {kind: [value] if kind == "and" else value}
    return value


@pytest.mark.parametrize("levels", [MAX_NESTING + 1, 3_000, 100_000])
@pytest.mark.parametrize("kind", ["list", "and", "not", "anything"])
def test_a_value_nested_deep_is_refused_under_every_key(engine, kind, levels):
    """JSON that json.loads read (Python 3.14 on Linux: 100 000 deep) and the engine then ran out of stack over, repeating the value in a message or walking it:
    a RecursionError for 9 keys. A pair of mappings (`compare` of a difference) goes the same way as a request."""
    value = deep(kind, levels)
    asked = [{"measures": ["revenue"], **A, k: value} for k in sorted(REQUEST_KEYS)] + [{"measures": ["revenue"], **A, "filters": {"country": value}}, value]
    for request in asked:
        for ask in (engine.compile, engine.run, engine.sql, lambda r: compile_query(engine.model, r)):
            with pytest.raises(QueryError, match="at most 128 deep|expected a mapping") as e:
                ask(request)
            assert e.value.alternatives_to(request) == ()
        assert not nearest(engine.model, request).alternatives


def test_the_nesting_of_a_request_is_counted():
    shallow(deep("list", MAX_NESTING))
    shallow({"measures": [], "filters": {"country": ["DE"] * 10_000}})
    with pytest.raises(QueryError, match="at most 128 deep"):
        shallow(deep("list", MAX_NESTING + 1))


def test_the_http_example_refuses_json_nested_too_deep(con):
    """json.loads raises RecursionError (not ValueError) for JSON nested some thousand deep: the handler crashed. Python 3.14 on Linux reads it: the engine refuses it."""
    spec = importlib.util.spec_from_file_location("http_handler", MODEL.parents[1] / "http_handler.py")
    http_handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(http_handler)
    status, data = http_handler.handle(Engine.from_file(MODEL, con=con), "POST", "/query", b"[" * 100_000 + b"]" * 100_000)
    assert status == 400 and ("JSON" in data["error"] or "expected a mapping" in data["error"])
    body = b'{"measures": ["revenue"], "as_of": ' + b"[" * 100_000 + b"]" * 100_000 + b"}"
    status, data = http_handler.handle(Engine.from_file(MODEL, con=con), "POST", "/query", body)
    assert status == 400 and "deep" in data["error"]


def test_the_mcp_server_refuses_a_request_past_a_limit(con):
    pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.mcp_server import server

    async def run():
        async with Client(server(Engine.from_file(MODEL, con=con))) as c:
            return await c.call_tool("query", {"request": {"measures": ["f13"], "formulas": doubling(13), **A}})
    t = time.perf_counter()
    result = asyncio.run(run())
    assert result.is_error and "BAD_FORMULA" in "".join(getattr(c, "text", "") for c in result.content)
    assert time.perf_counter() - t < in_time(10)
    assert json.dumps(doubling(13))


def test_the_reference_gives_every_limit_with_its_number():
    from pathlib import Path

    from maratus import limits
    text = (Path(__file__).resolve().parents[1] / "docs" / "reference.md").read_text(encoding="utf-8").split("### limits\n", 1)[1].split("\n## ", 1)[0]
    for name in (n for n in vars(limits) if n.startswith("MAX_")):
        assert f"| `{name}` | {getattr(limits, name):,} |".replace(",", " ") in text, name


def test_a_model_of_measures_that_double_loads_at_once():
    """The model's check for a measure that refers to itself walked every path: `d1 = d0 + d0`, `d2 = d1 + d1`, ...
    visited d0 2^n times (a model of 30 such measures never finished loading). Each measure is now walked once."""
    import yaml

    from maratus import build
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"d0": {"expr": "revenue"}, **{f"d{i}": {"expr": f"d{i - 1} + d{i - 1}"} for i in range(1, 31)}}
    start = time.perf_counter()
    build(raw)
    assert time.perf_counter() - start < in_time(5)


BIG = """
name: big
facts: {ev: {table: ev, date: d}}
dimensions: {k: {table: ev}}
measures: {n: {fact: ev, agg: count}}
"""


def test_a_server_cuts_a_long_answer_in_the_database():
    """A request by a key of a million values: the MCP server read every row into its memory and cut the answer to 1 000
    afterwards (1 million rows: 8 s and 230 MB; 3 million: 21 s and 680 MB); the HTTP example sent them all. Both now
    ask the database for one row more than they show, and say that rows were cut."""
    import duckdb
    import yaml

    from maratus import build
    con = duckdb.connect()
    con.execute("CREATE TABLE big_ev AS SELECT DATE '2026-01-01' + CAST(i % 300 AS INTEGER) AS d, 'k' || i AS k FROM range(1000000) t(i)")
    engine = Engine(build(yaml.safe_load(BIG)), {"ev": "big_ev"}, con=con)
    request = {"measures": ["n"], "by": ["k"], "as_of": "2026-12-31"}
    pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.mcp_server import server

    async def run():
        async with Client(server(engine)) as c:
            return [await c.call_tool("query", {"request": r, "sql": True}) for r in (request, {**request, "limit": 5}, {**request, "limit": "x"})]
    t = time.perf_counter()
    cut, five, wrong = asyncio.run(run())
    data = cut.structured_content
    assert len(data["rows"]) == 1000 and data["sql"].rstrip().endswith("LIMIT 1001") and data["notes"][-1]["code"] == "ROWS_CUT"
    assert len(five.structured_content["rows"]) == 5 and five.structured_content["notes"] == []
    assert wrong.is_error and "limit: expected an integer" in "".join(c.text for c in wrong.content)
    spec = importlib.util.spec_from_file_location("http_handler", MODEL.parents[1] / "http_handler.py")
    http_handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(http_handler)
    status, data = http_handler.handle(engine, "POST", "/query", json.dumps(request).encode())
    assert status == 200 and len(data["rows"]) == http_handler.MAX_ROWS and data["notes"][-1]["code"] == "ROWS_CUT"
    assert time.perf_counter() - t < in_time(20)
