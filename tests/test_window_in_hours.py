"""A life window in hours around the anchor's moment (`seen@anchor(account)@life(-24, -1, hour)`: the events of the 24
hours before the account was opened): hour 0 starts at the moment, hour -1 ends there. The cohort is a day: it is old
enough when the window has ended for an anchor at any time of that day. The shop's accounts are opened at a time of the
sign-up day, so whole days and hours give other numbers. Every engine test compares with SQL written by hand."""
from __future__ import annotations

import copy

import pytest
import yaml
from conftest import MODEL
from hypothesis import strategies as st
from reference import Data
from test_differential import RAW, case, compare, data, dirty, dirty_backend, held_data, requests, sharded, sort_kept, with_roles

from maratus import Engine, QueryError, build
from maratus.model import life_window
from maratus.model.refs import hours_life

__all__ = ["data", "dirty", "dirty_backend"]        # fixtures

AS_OF = "2026-04-30"
SHOP = "events e JOIN customers c USING (customer_id)"


def _with_account(raw: dict) -> dict:
    raw["entity"]["anchors"]["account"] = "signup_at"
    raw["measures"]["seen"] = {"fact": "events", "agg": "count"}
    raw["dimensions"]["seen_first_day"] = {"measure": "seen@anchor(account)@life(0, 23, hour)"}
    return raw


def _engine(dialect: str = "duckdb") -> Engine:
    return Engine(build(_with_account(yaml.safe_load(MODEL.read_text(encoding="utf-8")))), dialect=dialect)


def _rows(backend, q: dict) -> list[tuple]:
    return [tuple(r) for r in backend.query(_engine(backend.name).compile({"as_of": AS_OF, **q}).sql)]


def test_the_hours_around_the_account(con, backend):
    """The 48 hours before and the 36 after, by hand; the whole days that hold them have more events."""
    got = _rows(backend, {"measures": ["seen@anchor(account)@life(-48, -1, hour)", "seen@anchor(account)@life(0, 35, hour)", "seen@anchor(account)@life(12, 35, hour)"]})
    want = con.execute(f"""SELECT count(*) FILTER (WHERE event_time >= signup_at - INTERVAL 48 HOUR AND event_time < signup_at),
               count(*) FILTER (WHERE event_time >= signup_at AND event_time < signup_at + INTERVAL 36 HOUR AND signup_date <= DATE '{AS_OF}' - 2),
               count(*) FILTER (WHERE event_time >= signup_at + INTERVAL 12 HOUR AND event_time < signup_at + INTERVAL 36 HOUR AND signup_date <= DATE '{AS_OF}' - 2)
        FROM {SHOP} WHERE signup_date <= DATE '{AS_OF}'""").fetchall()
    days = con.execute(f"SELECT count(*) FROM {SHOP} WHERE CAST(event_time AS DATE) BETWEEN signup_date - 2 AND signup_date AND signup_date <= DATE '{AS_OF}'").fetchone()
    assert got == want and 0 < want[0][0] < days[0] and 0 < want[0][2] < want[0][1]


def test_by_the_anchors_month_shifted_and_in_a_period(con, backend):
    """The period and the month are the anchor's; a shift moves the days counted on, not the time between two moments."""
    ref = "seen@anchor(account)@life(-100, 47, hour)"
    q = {"measures": [ref, f"{ref}@shift(-1, month)"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"]}
    want = con.execute(f"""WITH h AS (SELECT date_trunc('month', signup_date) AS m, count(*) AS n FROM {SHOP}
                               WHERE event_time >= signup_at - INTERVAL 100 HOUR AND event_time < signup_at + INTERVAL 48 HOUR GROUP BY 1)
        SELECT CAST(m.m AS DATE), coalesce(h.n, 0), coalesce(p.n, 0) FROM (SELECT unnest([DATE '2026-01-01', DATE '2026-02-01', DATE '2026-03-01']) AS m) m
        LEFT JOIN h ON h.m = m.m LEFT JOIN h p ON p.m = m.m - INTERVAL 1 MONTH ORDER BY 1""").fetchall()
    assert _rows(backend, q) == want and len({w[1] for w in want}) == 3 and all(w[1] and w[2] for w in want)


def test_ends_are_read_at_the_moment_a_row_ends(con, backend):
    """Tickets closed in the hours around the account's opening: the time of the end, not of the start nor its midnight."""
    got = _rows(backend, {"measures": ["tickets_closed@anchor(account)@life(-400, 299, hour)"]})
    want = con.execute(f"""SELECT count(*) FROM tickets t JOIN customers c USING (customer_id) WHERE closed_at >= opened_at AND CAST(closed_at AS DATE) <= DATE '{AS_OF}'
        AND closed_at >= signup_at - INTERVAL 400 HOUR AND closed_at < signup_at + INTERVAL 300 HOUR AND signup_date <= DATE '{AS_OF}' - 13""").fetchall()
    assert got == want and want[0][0] > 5


def test_a_dimension_of_the_first_day(con, backend):
    """Events of the first 24 hours per customer, as a dimension: empty for an account opened too late to have had them."""
    got = _rows(backend, {"measures": ["signed_up"], "by": ["seen_first_day"]})
    want = con.execute(f"""SELECT CASE WHEN c.signup_date <= DATE '{AS_OF}' - 1 THEN (SELECT count(*) FROM events e WHERE e.customer_id = c.customer_id
                                    AND e.event_time >= c.signup_at AND e.event_time < c.signup_at + INTERVAL 24 HOUR) END AS k, count(*)
                           FROM customers c WHERE c.signup_date <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert got == want and len(want) >= 3


def test_a_row_after_as_of_changes_nothing(con):
    """Accounts of the last days: a window not over for an anchor of the day is not counted, whatever comes after as_of."""
    q = {"measures": ["seen@anchor(account)@life(-24, -1, hour)", "seen@anchor(account)@life(0, 23, hour)", "seen@anchor(account)@life(-24, 29, hour)@shift(1, month)"],
         "by": ["day"], "period": ["2026-01-20", "2026-02-10"], "as_of": "2026-02-10"}
    sql = _engine().compile(q).sql
    before = con.execute(sql).fetchall()
    con.execute("BEGIN")
    try:
        con.execute("INSERT INTO events SELECT * REPLACE (TIMESTAMP '2026-02-11 00:00:00' AS event_time) FROM events")
        con.execute("INSERT INTO events SELECT e.* REPLACE (c.signup_at + INTERVAL 23 HOUR AS event_time) FROM events e JOIN customers c USING (customer_id) "
                    "WHERE CAST(c.signup_at + INTERVAL 23 HOUR AS DATE) > DATE '2026-02-10'")
        assert con.execute(sql).fetchall() == before and any(r[1] for r in before)
    finally:
        con.execute("ROLLBACK")


def test_hours_as_written():
    """The days that hold the hours of an anchor at any time of its day, and a day more where the clocks may change."""
    assert life_window("life(-24, -1, hour)").hours == (-24, -1) and life_window("life(0, 23, hour)")[:2] == (0, 1)
    assert hours_life(0, 23, clocks=True)[:2] == (0, 2) and hours_life(-24, -1, clocks=True)[1] == 0
    with pytest.raises(ValueError, match="first hour of life comes after"):
        life_window("life(-1, -4, hour)")


@pytest.mark.parametrize(("ref", "error"), [
    ("spend@life(-4, -1, hour)", "spend has no entity"),
    ("subscribers@life(0, 4, hour)", "is a state, read on whole days"),
    ("seen@life(0, 4, hour)@D7", "already inside another life window"),
])
def test_refused(ref, error):
    with pytest.raises(QueryError, match=error):
        _engine().compile({"measures": [ref], "as_of": AS_OF})


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_compiles_on_every_dialect(dialect):
    q = {"measures": ["seen@life(-7, 29, hour)", "tickets_closed@anchor(account)@life(0, 23, hour)"], "by": ["cohort_month"], "as_of": AS_OF}
    assert "__since_start" in _engine(dialect).compile(q).sql


HOURS_RAW = _with_account(copy.deepcopy(RAW))
HOURS_MODEL = build(HOURS_RAW)
HOURS_REF = with_roles(HOURS_MODEL)
HOURS_DATA: list[Data] = []
HOURS = ["life(-24, -1, hour)", "life(0, 23, hour)", "life(-500, 499, hour)", "life(24, 399, hour)"]
COUNTED = ["seen", "sold_n", "sold_n", "carts", "revenue", "orders", "tickets_opened", "tickets_closed", "aov"]


@st.composite
def hour_requests(draw):
    """A drawn request with measures counted in hours around an anchor."""
    req = draw(requests())
    refs = [f"{draw(st.sampled_from(COUNTED))}@{draw(st.sampled_from(['anchor(account)@', 'anchor(signup)@', '']))}{draw(st.sampled_from(HOURS))}"
            f"{draw(st.sampled_from(['', '', '@no_whales', '@shift(-1, month)', '@shift(1, week)', '@last(2, month)', '@paid']))}" for _ in range(draw(st.integers(1, 2)))]
    req["measures"] = [*req["measures"][:1], *(r for r in dict.fromkeys(refs))]
    if draw(st.booleans()):
        req["anchor"] = "account"
    return sort_kept(req)


@case({"measures": ["tickets_closed@anchor(account)@life(-500, 499, hour)@shift(1, week)"], "by": ["month"], "as_of": "2026-03-20"})
# a model with instants in a zone of changing clocks: the youngest cohort waits a day more, whatever fact is read
@case({"measures": ["tip_share", "revenue@life(0, 23, hour)@paid"], "by": ["cohort_fiscal_quarter", "quarter"], "as_of": "2026-03-19"})
# a cohort of 27 February has lived the 400 hours by as_of: its order of 15 March counts, though a month later is after as_of
@case({"measures": ["revenue@life(24, 399, hour)", "revenue@life(24, 399, hour)@shift(-1, month)"], "by": [], "as_of": "2026-04-13", "anchor": "signup"})
@case({"measures": ["any_buy.carted", "seen@anchor(signup)@life(-24, -1, hour)@no_whales", "sold_n@anchor(account)@life(-500, 499, hour)@shift(-1, month)"],
       "by": ["first_plan", "segment"], "as_of": "2026-04-29", "anchor": "signup"})
@sharded(hour_requests)
def test_hours_agree_with_reference(dirty, dirty_backend, data, req):
    held = held_data(HOURS_DATA, HOURS_REF, dirty)
    held.bound()
    compare(dirty, dirty_backend, held, req, (HOURS_MODEL, HOURS_REF))


def test_a_window_of_another_anchor_beside_a_filter_through_a_bridge():
    """It ended in a KeyError: the count of a counter's falls asked for the rows of an instance another statement reads (23 Dec 2026)."""
    request = {"measures": ["tickets_opened", "carts@anchor(account)@life(0, 23, hour)"], "by": ["segment"], "as_of": "2026-05-18",
               "filters": {"category": {"in": ["gifts", "toys"], "every": True}}}
    assert "f_events" in Engine(HOURS_MODEL, dialect="duckdb").compile(request).sql
