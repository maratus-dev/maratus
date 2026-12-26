"""The note of the MCP server on a month (a week, a quarter) that is not over: a real model set 14 days of April against the whole of March."""
from __future__ import annotations

import json

import pytest
from test_mcp import session, text

AS_OF = "2026-04-14"


def asked(con, *requests: dict) -> list[dict]:
    _, answers = session(con, *(("query", {"request": {"as_of": AS_OF, **r}}) for r in requests), max_rows=50)
    return [json.loads(text(a)) for a in answers]


def test_a_long_answer_keeps_its_totals_row(con):
    """The server cut the rows past its limit and the totals row with them: a real model asked for the orders with a voucher, one by one, for the sake of that row."""
    _, (whole, kept) = session(con, *(("query", {"request": {"measures": ["revenue"], "by": ["day"], "period": ["2026-02-01", "2026-03-31"], "as_of": AS_OF, "having": {"revenue": {"gt": 5000}},
                                                             "totals": totals}}) for totals in (True, "shown")), max_rows=5)
    days = con.execute("SELECT sum(amount) FROM orders WHERE order_date BETWEEN '2026-02-01' AND '2026-03-31' GROUP BY order_date").fetchall()
    for answer, want in ((whole, sum(v for v, in days)), (kept, sum(v for v, in days if v > 5000))):
        rows, note = json.loads(text(answer))["rows"], json.loads(text(answer))["notes"][-1]
        assert len(rows) == 6 and [r[-1] for r in rows] == [False] * 5 + [True] and rows[-1][1] == pytest.approx(float(want))
        assert note["code"] == "ROWS_CUT" and note["text"].endswith("is of the whole answer, not of the rows left")


def so_far(answer: dict) -> str | None:
    return next((n["text"] for n in answer["notes"] if n["code"] == "PERIOD_NOT_OVER"), None)


def test_the_row_of_a_month_not_over_says_how_much_it_holds_and_what_to_set_it_against(con):
    """April to the 14th: 14 of 30 days. The measure the note names gives March's first 14 days, not its 31: counted by hand in SQL."""
    plain, = asked(con, {"measures": ["orders"], "by": ["month"], "period": ["2026-03-01", AS_OF]})
    said = so_far(plain)
    assert plain["notes"][0]["code"] == "PERIOD_NOT_OVER" and said.startswith("not over: the row 2026-04-01 of month holds 14 of the 30 days of its month")
    assert "orders@shift(-1, month)" in said
    compared, = asked(con, {"measures": ["orders", "orders@shift(-1, month)"], "by": ["month"], "period": ["2026-04-01", AS_OF]})
    want = con.execute(f"""SELECT count(*) FILTER (WHERE order_date BETWEEN '2026-04-01' AND '{AS_OF}'), count(*) FILTER (WHERE order_date BETWEEN '2026-03-01' AND '2026-03-14'),
                                  count(*) FILTER (WHERE order_date BETWEEN '2026-03-01' AND '2026-03-31') FROM orders""").fetchone()
    assert tuple(compared["rows"][0][1:]) == want[:2] and want[1] != want[2] and so_far(compared) is None       # set against the same days already


@pytest.mark.parametrize(("request_", "holds"), [
    ({"by": ["country", "quarter"]}, "the row 2026-04-01 of quarter holds 14 of the 91 days of its quarter"),
    ({"by": ["week"]}, "the row 2026-04-13 of week holds 2 of the 7 days of its week"),
    ({"by": ["month"], "period": ["2026-04-06", AS_OF]}, "the row 2026-04-01 of month holds 9 of the 30 days"),
    ({"period": "this month"}, "`period` holds 14 of the 30 days of its month"),
    ({"by": ["country"], "period": ["2026-01-01", AS_OF]}, "`period` holds 104 of the 365 days of its year"),
    ({"by": ["day"]}, None), ({"by": ["month"], "as_of": "2026-03-31"}, None),                    # over
    ({"by": ["month"], "period": ["2026-03-01", "2026-03-14"]}, None),                             # cut by who asked
    ({"by": ["cohort_month"]}, None), ({"by": ["month"], "period": ["2026-02-01", "2026-03-31"]}, None), ({"period": "last 7 days"}, None),
])
def test_which_answers_have_it(con, request_, holds):
    said = so_far(asked(con, {"measures": ["orders"], **request_})[0])
    assert (said is None) if holds is None else (said is not None and holds in said)
