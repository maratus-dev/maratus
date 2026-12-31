"""Three whole conversations over MCP, played by a script as an assistant that knows only what it has read: each word of its requests comes from an answer before it.
The numbers it would say are held to queries written by hand."""
from __future__ import annotations

import asyncio
import json
import re

import pytest
from conftest import MODEL

from maratus import Engine

pytest.importorskip("mcp")
from mcp.client import Client

from maratus.mcp_server import server


def talk(con, conversation):
    """The conversation (a coroutine function of `call`) over a server in memory; `call(tool, **arguments)`: (whether refused, the text or the JSON)."""
    async def run():
        async with Client(server(Engine.from_file(MODEL, con=con))) as c:
            async def call(tool: str, **given):
                r = await c.call_tool(tool, given)
                text = "".join(getattr(x, "text", "") for x in r.content)
                return r.is_error, text if r.is_error else json.loads(text)
            await conversation(call)
    asyncio.run(run())


def test_a_plain_question(con):
    """"How much did we sell in Germany in each month of the first quarter?": sales is revenue, Germany is DE, as the server says."""
    async def conversation(call):
        _, seen = await call("catalog")
        measure = next(m for m, line in seen["measures"].items() if "sales" in line)
        assert seen["data_days"]["orders"] == [str(d) for d in con.execute("SELECT min(order_date), max(order_date) FROM orders").fetchone()]       # the quarter is there
        where = next(d for d in seen["dimensions"] if d == "country")
        _, found = await call("values", dimension=where, search="d")
        assert [v["value"] for v in found["values"]] == ["DE"]
        request = {"measures": [measure], "by": ["month"], "filters": {where: ["DE"]}, "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-01", "totals": True}
        assert set(request) <= set(seen["request"])
        refused, answer = await call("query", request=request)
        want = con.execute("""SELECT CAST(date_trunc('month', o.order_date) AS VARCHAR)[:10], sum(o.amount) FROM orders o JOIN customers c USING (customer_id)
            WHERE c.country = 'DE' AND o.order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1 ORDER BY 1""").fetchall()
        assert not refused and answer["notes"] == [] and answer["dates"]["as_of"] == "2026-04-01"
        assert [r[0] for r in answer["rows"][:-1]] == [m for m, _ in want] and [r[1] for r in answer["rows"][:-1]] == pytest.approx([v for _, v in want])
        assert answer["rows"][-1][1] == pytest.approx(sum(v for _, v in want)) and answer["rows"][-1][-1] is True      # the total asked for, not added up
    talk(con, conversation)


def test_a_refusal_repaired_by_what_it_says(con):
    """"New customers by channel": a customer has no channel, an order has; the server names the channel that brought the customer, and an unknown word of a rarer key's
    shape sends to its topic, whose words are enough to repair it."""
    async def conversation(call):
        refused, text = await call("query", request={"measures": ["new_custmers"], "by": ["channel"]})
        assert refused and "UNKNOWN_MEASURE" in text
        meant = re.search(r"did you mean (\w+)\?", text)[1]
        near = json.loads(text.split("alternatives: ", 1)[1])       # the right name by a channel it reaches, first; another measure is "a close name", another question
        assert near[0]["request"] == {"measures": [meant], "by": ["acq_channel"]} and "has no link to channel" in near[0]["change"]
        assert all((a["request"]["measures"] == [meant]) is ("the closest name" in a["change"]) for a in near)
        refused, answer = await call("query", request={"measures": [meant], "by": ["channel"]})        # the spelling taken
        assert not refused and any(n["code"] == "NO_LINK" for n in answer["notes"])       # ... but the column is empty, and the answer says why and what would do
        better = answer["alternatives"][0]
        assert better["request"] == {"measures": ["new_customers"], "by": ["acq_channel"]} and "acq_channel instead of channel" in better["change"]
        _, answer = await call("query", request={**better["request"], "as_of": "2026-04-30"})
        want = dict(con.execute("""SELECT g.channel, count(*) FROM customers c LEFT JOIN campaigns g ON g.campaign_id = c.acq_campaign_id
            WHERE c.first_order_date <= '2026-04-30' GROUP BY 1""").fetchall())
        assert {r[0]: r[1] for r in answer["rows"]} == want

        wrong = {**better["request"], "by": ["cohort_month", "acq_channel"], "subtotals": "month", "as_of": "2026-04-30"}
        refused, text = await call("query", request=wrong)
        topic = re.search(r"catalog\(topic='(\w+)'\)", text)
        assert refused and topic
        _, told = await call("catalog", topic=topic[1])
        assert "cohort_month" not in json.dumps(told) and {"type": "boolean"} in told["keys"]["subtotals"]["anyOf"]
        refused, answer = await call("query", request={**wrong, "subtotals": True})
        assert not refused and "is_total_acq_channel" in [c["name"] for c in answer["columns"]]
    talk(con, conversation)


def test_why_did_it_fall(con):
    """"Revenue fell in April, why?": first that it did, then the countries that carry the fall, then the rows of the largest; the number of orders or their size; and the same
    question of a ratio, where nothing explains it beyond the noise and the answer says so."""
    april = {"period": ["2026-04-01", "2026-04-30"], "as_of": "2026-04-30"}

    async def conversation(call):
        _, answer = await call("query", request={"measures": ["revenue", "revenue@delta(-1, month)"], **april})
        now, change = answer["rows"][0]
        by_month = dict(con.execute("SELECT month(order_date), sum(amount) FROM orders WHERE order_date BETWEEN '2026-03-01' AND '2026-04-30' GROUP BY 1").fetchall())
        assert now == pytest.approx(by_month[4]) and change == pytest.approx(by_month[4] - by_month[3]) and change < 0

        refused, text = await call("why", ask="dimensions", request={"measures": ["revenue"], **april})
        assert refused and "`why` (ask groups)" in text and "change_by" not in text and "mix_rate" not in text      # a sum: sent to the question it has an answer to
        _, answer = await call("why", ask="groups", request={"measures": ["revenue"], **april}, dimension="country")
        first, whole = answer["rows"][0], answer["rows"][-1]
        want = con.execute("""SELECT c.country, sum(CASE WHEN o.order_date >= '2026-04-01' THEN o.amount ELSE -o.amount END) FROM orders o JOIN customers c USING (customer_id)
            WHERE o.order_date BETWEEN '2026-03-01' AND '2026-04-30' GROUP BY 1 ORDER BY 2 LIMIT 1""").fetchone()
        assert whole[-1] is True and whole[3] == pytest.approx(change) and (first[0], first[3]) == (want[0], pytest.approx(want[1]))
        assert first[4] == pytest.approx(want[1] / change) and "sql" not in answer

        _, answer = await call("why", ask="definitions", split="formula", request={"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30"},
                               end={"measures": ["aov"], **april})
        start, *parts, end = answer["rows"]                       # the average order rose, on less revenue and fewer orders: a part of each
        assert [p[2] for p in parts] == ["revenue", "orders"] and parts[0][3] < 0 < parts[1][3]
        assert sum(p[3] for p in parts) == pytest.approx(end[3] - start[3])
        _, answer = await call("rows", request={"measures": ["revenue"], "by": ["country"], **april}, cell={"country": first[0]}, limit=3)
        assert len(answer["rows"]) == 3 and answer["notes"][0]["code"] == "ROWS_CUT"

        _, answer = await call("why", ask="dimensions", request={"measures": ["aov"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-03-01"}, dimensions=["country", "acq_channel"])
        assert answer["rows"] == [] and "WITHIN_NOISE" in [n["code"] for n in answer["notes"]]
    talk(con, conversation)


@pytest.mark.parametrize(("given", "said"), [
    ({"ask": "groups"}, "give `dimension`"),
    ({"ask": "groups", "dimension": ["country", "status"]}, "ask mix takes a pair"),
    ({"ask": "groups", "dimension": "country", "volume": "orders"}, "does not read `volume`: leave it out, or ask mix, dimensions, tree"),
    ({"ask": "mix", "dimension": "country", "end": {"measures": ["orders"]}}, "does not read `end`: leave it out, or ask definitions"),
    ({"ask": "mix", "dimension": "country", "sent": "2026-04-02"}, "ask `groups`"),
    ({"ask": "dimensions", "sent": "2026-04-02", "shift": [-1, "year"]}, "does not read `shift` with `sent`"),
    ({"ask": "drivers"}, "Input should be 'groups', 'mix', 'dimensions', 'tree' or 'definitions'"),
])
def test_what_a_question_does_not_read_is_refused(con, given, said):
    """A parameter passed over in silence would be taken for one that was used."""
    async def conversation(call):
        refused, text = await call("why", request={"measures": ["aov"], "period": "last 1 month", "as_of": "2026-04-01"}, **given)
        assert refused and said in text, text
    talk(con, conversation)


def test_each_question_of_why_is_the_engine_s_own_answer(con):
    """Nothing the eight tools of before gave is lost: `why` and `rows` give the rows of the engine's methods."""
    engine = Engine.from_file(MODEL, con=con)
    aov, revenue = ({"measures": [m], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01"} for m in ("aov", "revenue"))
    paid, dims = {**revenue, "measures": ["revenue@paid"]}, ["country", "acq_channel"]
    sent = "2026-03-20T09:00"
    pairs = [
        ("why", {"ask": "groups", "request": revenue, "dimension": "country", "shift": [-1, "month"], "limit": 2}, engine.change_by(revenue, "country", [-1, "month"], 2)),
        ("why", {"ask": "mix", "request": aov, "dimension": dims}, engine.mix_rate(aov, dims)),
        ("why", {"ask": "dimensions", "request": revenue, "volume": "orders", "dimensions": dims}, engine.drivers(revenue, None, "orders", dims)),
        ("why", {"ask": "tree", "request": aov, "dimensions": dims, "depth": 1, "branches": 1}, engine.drivers_tree(aov, None, None, dims, 1, 1)),
        ("why", {"ask": "definitions", "request": revenue, "end": paid}, engine.difference(revenue, paid)),
        ("rows", {"request": revenue, "end": paid, "limit": 4}, engine.difference_rows(revenue, paid, limit=4)),
        ("why", {"ask": "groups", "request": revenue, "sent": sent, "dimension": "day"}, engine.revision(revenue, sent, "day")),
        ("why", {"ask": "dimensions", "request": aov, "sent": sent, "dimensions": dims}, engine.revision_drivers(aov, sent, None, dims))]

    async def conversation(call):
        for tool, given, want in pairs:
            refused, answer = await call(tool, **given)
            assert not refused, answer
            whole = json.loads(json.dumps(want.to_dict(), default=str))
            assert answer["columns"] == whole["columns"] and [n["code"] for n in answer["notes"]] == [n["code"] for n in whole["notes"]]
            assert [[pytest.approx(v) if isinstance(v, float) else v for v in r] for r in whole["rows"]] == answer["rows"], given
            assert not re.search(r"change_by|mix_rate|drivers_tree|difference_rows|revision_drivers", json.dumps(answer["notes"]))
    talk(con, conversation)
