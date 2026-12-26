"""The MCP server: its tools, called through an MCP client as an assistant calls them."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from conftest import MODEL

from maratus import Engine

mcp = pytest.importorskip("mcp")
from mcp.client import Client

from maratus.mcp_server import server


def session(con, *calls: tuple[str, dict], allow_sql: bool = False, max_rows: int = 3):
    """Tools listed, then each call's result, in one client session over the server in memory."""
    async def run():
        async with Client(server(Engine.from_file(MODEL, con=con), max_rows=max_rows, allow_sql=allow_sql)) as c:
            tools = (await c.list_tools()).tools
            return tools, [await c.call_tool(name, args) for name, args in calls]
    return asyncio.run(run())


def text(result) -> str:
    return "".join(getattr(c, "text", "") for c in result.content)


def test_five_tools_that_only_read_and_a_reference_explained(con):
    tools, (catalog, explain) = session(con, ("catalog", {}), ("catalog", {"names": ["arppu@paid"]}))
    assert {t.name for t in tools} == {"catalog", "values", "query", "rows", "why"}
    assert all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in tools)
    assert "arpu" in json.loads(text(catalog))["measures"]
    assert json.loads(text(explain))["names"]["arppu@paid"]["counts"].startswith("arppu@paid = CASE WHEN")


def test_the_answers_are_json_on_one_line(con):
    """The package writes a dict with indents, two thirds of the schema of a request; an assistant's user pays for each."""
    _, answers = session(con, ("catalog", {}), ("catalog", {"topic": "define"}), ("query", {"request": {"measures": ["revenue"], "by": ["month"], "as_of": "2026-03-20"}}))
    for a in answers:
        assert "\n" not in text(a) and json.loads(text(a)) == a.structured_content and not a.is_error
    assert text(answers[0]) == json.dumps(answers[0].structured_content, ensure_ascii=False, separators=(",", ":"))


def test_what_is_read_before_the_first_question_is_small(con):
    """The catalog and the schema came whole, 109,000 characters for the shop; now the overview, with the list of the tools and the server's instructions."""
    async def run():
        async with Client(server(Engine.from_file(MODEL, con=con))) as c:
            tools = (await c.list_tools()).tools
            return c.instructions, tools, text(await c.call_tool("catalog", {}))
    instructions, tools, overview = asyncio.run(run())
    listed = sum(len(t.name) + len(t.description) + len(json.dumps(t.input_schema)) for t in tools)
    assert len(overview) < 13_500 and listed < 6_000 and all("title" not in p for t in tools for p in t.input_schema["properties"].values()) and len(instructions) < 2_500


def test_the_statement_comes_only_when_asked_for(con):
    """A search of drivers holds a statement for each dimension, 186,000 characters that every answer carried."""
    req = {"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01"}
    _, answers = session(con, *((tool, {**given, **({"sql": True} if sql else {})}) for sql in (False, True) for tool, given in (
        ("query", {"request": req}), ("why", {"ask": "dimensions", "request": req, "dimensions": ["country"]}), ("rows", {"request": req, "measure": "aov", "limit": 1}))))
    got = [a.structured_content for a in answers[:2] + answers[3:5]]
    assert ["sql" in x for x in got] == [False, False, True, True] and got[2]["sql"].startswith("WITH")
    assert {k: v for k, v in got[2].items() if k != "sql"} == got[0]


def test_the_instructions_tell_the_assistant_to_state_the_as_of(con):
    """Without a model timezone the default as_of is the date of the machine that runs the server, so an assistant
    reporting a number states the answer's as_of, which the answer carries under `dates`."""
    async def run():
        async with Client(server(Engine.from_file(MODEL, con=con))) as c:
            return c.instructions
    instructions = asyncio.run(run())
    assert "state the answer's `as_of` (the answer carries it under `dates`)" in instructions
    assert "without a model `timezone`" in instructions
    assert "the default `as_of` is the date of the machine that runs the server" in instructions


def test_a_query_not_run_gives_the_sql_and_its_notes(con):
    _, (ok, wrong) = session(con, ("query", {"request": {"measures": ["revenue", "spend"], "by": ["country"], "period": "last month",
                                                         "as_of": "2026-03-20"}, "run": False}),
                             ("query", {"request": {"measures": ["revenue@whales"]}, "run": False}))
    data = ok.structured_content or json.loads(text(ok))
    assert data["sql"].startswith("WITH") and data["columns"] == ["country", "revenue", "spend"]
    assert data["dates"] == {"as_of": "2026-03-20", "period": ["2026-02-01", "2026-02-28"], "cohort": None}
    assert [n["code"] for n in data["notes"]] == ["NO_LINK"]
    assert wrong.is_error and "unknown modifier 'whales'" in text(wrong)


def test_values_of_a_dimension_as_written_in_the_data(con):
    """An assistant asked about Germany looks the value up before it writes the filter."""
    _, (found, every, wrong) = session(con, ("values", {"dimension": "country", "search": "d"}), ("values", {"dimension": "acq_channel", "limit": 1}),
                                       ("values", {"dimension": "month"}))
    data = found.structured_content or json.loads(text(found))
    assert data == {"dimension": "country", "values": [{"value": "DE", "rows": 139}], "complete": True}
    assert (every.structured_content or json.loads(text(every)))["complete"] is False
    assert wrong.is_error and "a calendar dimension" in text(wrong)


def test_a_query_answers_with_columns_rows_notes_and_sql_or_says_why_not(con):
    _, (ok, wrong) = session(con, ("query", {"request": {"measures": ["revenue", "spend"], "by": ["country"]}, "sql": True}),
                             ("query", {"request": {"measures": ["revenue@whales"]}}))
    data = ok.structured_content or json.loads(text(ok))
    assert not ok.is_error and [c["name"] for c in data["columns"]] == ["country", "revenue", "spend"] and len(data["rows"]) == 3
    assert {"code": "ROWS_CUT", "text": "only the first 3 rows: narrow the request, or use sort and limit"} in data["notes"] and any(n["code"] == "NO_LINK" and "no link to country" in n["text"] for n in data["notes"])
    assert data["sql"].startswith("WITH")
    assert wrong.is_error and text(wrong).endswith("UNKNOWN_MODIFIER: revenue@whales: unknown modifier 'whales'; did you mean no_whales?\nalternatives: "
                                                   '[{"request": {"measures": ["revenue@no_whales"]}, "change": "no_whales instead of whales: '
                                                   'the closest name", "kind": "name"}]')


def test_the_rows_behind_a_cell_and_what_explains_a_change(con):
    """An assistant asked why German revenue is what it is opens the cell's rows; asked why revenue grew, the countries
    that grew most. A cell of a key the request has not is refused with the reason."""
    request = {"measures": ["revenue"], "by": ["country", "month"], "as_of": "2026-04-01"}
    _, (rows, changes, wrong) = session(con, ("rows", {"request": request, "cell": {"country": "DE", "month": "2026-01-01"}, "columns": ["status"], "limit": 2, "sql": True}),
                                        ("why", {"ask": "groups", "request": {"measures": ["revenue"], "period": "last 1 month", "as_of": "2026-04-01"},
                                                     "dimension": "country", "limit": 1}),
                                        ("rows", {"request": request, "cell": {"channel": "paid"}}))
    data = rows.structured_content or json.loads(text(rows))
    assert [c["name"] for c in data["columns"]] == ["customer_id", "order_date", "status", "revenue"] and len(data["rows"]) == 2
    assert [n["code"] for n in data["notes"]] == ["ROWS_CUT"] and data["sql"].startswith("WITH")
    data = changes.structured_content or json.loads(text(changes))
    assert [c["name"] for c in data["columns"]] == ["country", "revenue", "revenue@shift(-1, month)", "change", "share", "is_total"]
    assert len(data["rows"]) == 2 and data["rows"][-1][-1] is True and data["dates"]["period"] == ["2026-03-01", "2026-03-31"]
    assert wrong.is_error and "not a key of `by`" in text(wrong)


def test_why_two_numbers_differ(con):
    """An assistant asked why the dashboard's number is not finance's sends the two requests; a count against a value is
    refused with the reason."""
    start = {"measures": ["revenue"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-01"}
    _, (ok, wrong) = session(con, ("why", {"ask": "definitions", "request": start, "end": {**start, "measures": ["revenue@paid"], "filters": {"country": "DE"}}}),
                             ("why", {"ask": "definitions", "request": {"measures": ["revenue", "orders"]}}))
    data = ok.structured_content or json.loads(text(ok))
    assert [c["name"] for c in data["columns"]] == ["step", "part", "value"]
    assert [r[1] for r in data["rows"]] == ["start: revenue", "measure: @paid added", "filters: country in (DE) added", "end: revenue@paid"]
    assert sum(r[2] for r in data["rows"][1:3]) == pytest.approx(data["rows"][3][2] - data["rows"][0][2])
    assert wrong.is_error and "CONFLICT: `why` (ask definitions): orders is a count" in text(wrong)



def test_the_rows_on_one_side_and_their_limit(con):
    """The rows only one of two requests counts: the paid orders of February left out of the start; a limit that is not a whole number from 1 to
    10 000 is refused before any SQL is written."""
    start = {"measures": ["revenue"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-01"}
    end = {**start, "measures": ["revenue@paid"]}
    _, (ok, *wrong) = session(con, ("rows", {"request": start, "end": end, "limit": 2}),
                              *(("rows", {"request": start, "end": end, "limit": n}) for n in (0, -1, 10_001, 10**12, "many")))
    data = ok.structured_content or json.loads(text(ok))
    assert len(data["rows"]) == 2 and {r[0] for r in data["rows"]} == {"start"}
    assert all(w.is_error for w in wrong)
    assert all("limit is a whole number from 1 to 10000" in text(w) for w in wrong[:4])

PAID = """SELECT date_trunc('month', o.order_date) AS m, sum(o.amount) AS rev FROM orders o JOIN campaigns c ON c.campaign_id = o.campaign_id
WHERE o.order_date >= '2026-02-01' AND o.order_date < '2026-04-01' AND o.status = 'completed' AND c.channel = 'paid' GROUP BY 1"""
PAID_REQUEST = {"measures": ["revenue@paid"], "by": ["month"], "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-04-01"}


def test_difference_sql_only_when_the_server_allows_sql(con):
    """Without allow_sql the tool that takes SQL is not listed and a call to it is an error; with it, it is listed, only
    reads, and answers as engine.difference_sql (the command difference-sql) does."""
    tools, (absent,) = session(con, ("difference_sql", {"sql": PAID, "request": PAID_REQUEST}))
    assert "difference_sql" not in {t.name for t in tools} and absent.is_error and "difference_sql" in text(absent)
    tools, (ok,) = session(con, ("difference_sql", {"sql": PAID, "request": PAID_REQUEST}), allow_sql=True, max_rows=100)
    tool = next(t for t in tools if t.name == "difference_sql")
    assert tool.annotations.read_only_hint and not tool.annotations.destructive_hint
    data = ok.structured_content or json.loads(text(ok))
    want = Engine.from_file(MODEL, con=con).difference_sql(PAID, PAID_REQUEST)
    assert [r[1:3] for r in data["rows"]] == [[r[1], r[2]] for r in want.rows]
    assert [r[3] for r in data["rows"]] == pytest.approx([r[3] for r in want.rows])
    assert {n["code"] for n in data["notes"]} >= {"DIFFERENCE_OUTSIDE", "DIFFERENCE_PAIRED"}


@pytest.mark.parametrize(("sql", "said"), [
    ("SELECT sum(amount) FROM orders; DROP TABLE orders", "several statements"),
    ("DROP TABLE orders", "not a SELECT (DROP)"),
    ("CREATE TABLE stolen AS SELECT * FROM customers", "not a SELECT (CREATE)"),
    ("INSERT INTO orders SELECT * FROM orders", "not a SELECT (INSERT)"),
    ("UPDATE orders SET amount = 0", "not a SELECT (UPDATE)"),
    ("COPY orders TO 'stolen.csv'", "not a SELECT (COPY)"),
    ("SELECT sum(amount) FROM orders WHERE getenv('HOME') = 'x'", "the function GETENV"),
    ("SELECT sum(amount) FROM read_csv('secret.csv')", "a table function"),
    ("SELECT sum(o.amount) FROM orders o JOIN '{secret}' s ON s.customer_id = o.customer_id WHERE s.secret = 42", "secret.csv is not in the database"),
    ('SELECT sum(o.amount) FROM orders o JOIN "{secret}" s ON s.customer_id = o.customer_id WHERE s.secret = 42', "secret.csv is not in the database"),
    ("SELECT sum(o.amount) FROM orders o JOIN information_schema.tables t ON t.table_name = o.status", "is not in the database"),
    ("SELECT sum(" + "(" * 3000 + "amount" + ")" * 3000 + ") FROM orders", "nested too deep"),
    ("SELECT sum(amount) FROM orders WHERE status = '" + "x" * 20_000 + "'", "at most 20,000"),
    ("WITH x AS (SELECT * FROM orders) SELECT sum(amount) FROM x", "a WITH (not read in this stage)"),        # the narrow reader over MCP
    ("SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT customer_id FROM customers)", "a subquery (not read in this stage)"),
])
def test_difference_sql_refuses_what_is_not_one_select_over_tables(con, tmp_path, sql, said):
    """With allow_sql, a query that is not one SELECT over tables by name (two statements, DDL, a write, a function outside
    the allow-list, a file on disk or DuckDB's own views named as a table, a parser's stack) is refused with the reason,
    and nothing ran: the tables are whole. The file exists: DuckDB would read it for a name it does not know."""
    secret = tmp_path / "secret.csv"
    secret.write_text("customer_id,secret\n1,42\n", encoding="utf-8")
    sql = sql.replace("{secret}", secret.as_posix())
    before = con.execute("SELECT count(*), sum(amount) FROM orders").fetchone()
    _, (refused,) = session(con, ("difference_sql", {"sql": sql}), allow_sql=True)
    assert refused.is_error and said in text(refused), text(refused)[:300]
    assert con.execute("SELECT count(*), sum(amount) FROM orders").fetchone() == before
    assert not con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'stolen'").fetchone()[0]


def test_why_a_number_changed(con):
    """An assistant asked why the average order rose splits it by a dimension, and asks which dimensions explain it; a
    sum without its volume is refused with the reason."""
    req = {"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01"}
    _, (split, found, wrong) = session(con, ("why", {"ask": "mix", "request": req, "dimension": "acq_channel"}),
                                       ("why", {"ask": "dimensions", "request": req, "dimensions": ["acq_channel", "country"]}),
                                       ("why", {"ask": "mix", "request": {**req, "measures": ["revenue"]}, "dimension": "country"}))
    data = split.structured_content or json.loads(text(split))
    assert [c["name"] for c in data["columns"]][-4:] == ["mix", "rate", "part", "is_total"]
    total = data["rows"][-1]
    assert total[-1] is True and total[5] + total[6] == pytest.approx(total[7])
    data = found.structured_content or json.loads(text(found))
    assert {r[0] for r in data["rows"]} <= {"acq_channel", "country"} and data["notes"][0]["code"] == "DRIVERS_CHANGE"
    assert wrong.is_error and "give `volume`" in text(wrong)


@pytest.mark.parametrize("allow_sql", [False, True])
def test_the_command_line_serves_over_stdio(tmp_path, allow_sql):
    """python -m maratus mcp MODEL DATABASE, as Claude Desktop or Claude Code start it; `--allow-sql` adds the
    tool difference_sql, and only it."""
    import sys

    import duckdb
    from conftest import DATA
    from mcp.client.stdio import StdioServerParameters
    db = tmp_path / "shop.duckdb"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)

    async def run():
        # the code of this checkout, not the one the environment installed (a model of this checkout may use keys it lacks)
        src = str(Path(__file__).resolve().parents[1] / "src")
        params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).with_name("command.py")), "mcp", str(MODEL), str(db),
                                                                     *(["--allow-sql"] if allow_sql else [])],
                                       env={**os.environ, "PYTHONPATH": src})
        async with Client(params) as c:
            return (await c.list_tools()).tools, await c.call_tool("query", {"request": {"measures": ["new_customers"]}})
    tools, result = asyncio.run(run())
    assert not result.is_error and (result.structured_content or json.loads(text(result)))["rows"] == [[400]]
    assert ("difference_sql" in {t.name for t in tools}) == allow_sql and len(tools) == 5 + allow_sql


def test_refused_requests_are_logged_for_the_model_s_owner(con, tmp_path):
    """What people asked that the model could not answer, one JSON line each; answered calls are not logged."""
    log = tmp_path / "refused.jsonl"

    async def run():
        async with Client(server(Engine.from_file(MODEL, con=con), refused=log)) as c:
            return [await c.call_tool(name, args) for name, args in [
                ("query", {"request": {"measures": ["sales"], "by": ["country"]}}), ("query", {"request": {"measures": ["revenue"]}}),
                ("values", {"dimension": "markt"}), ("catalog", {"names": ["revenue@whales"]})]]
    results = asyncio.run(run())
    assert [r.is_error for r in results] == [True, False, True, True]
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [(x["tool"], x["code"], x["suggestion"]) for x in lines] == [
        ("query", "UNKNOWN_MEASURE", "revenue"), ("values", "UNKNOWN_DIMENSION", "country"), ("catalog", "UNKNOWN_MODIFIER", "no_whales")]
    assert lines[0]["input"] == {"request": {"measures": ["sales"], "by": ["country"]}} and lines[0]["at"].endswith("+00:00")
    assert lines[2]["error"] == "revenue@whales: unknown modifier 'whales'; did you mean no_whales?"
