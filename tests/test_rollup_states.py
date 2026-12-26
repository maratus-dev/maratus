"""Rollups of states: a daily snapshot of what a fact of intervals holds, read where a state reads the days. Every answer
read from one is compared with a query written by hand against the raw tables (the moment each reading takes: the end of a
day for `closing` and `opening`, any moment of it for `average` and `each_day`), and with the answer the rows give."""
from __future__ import annotations

import copy
import re

import pytest
import yaml
from conftest import MODEL, known, said

from maratus import Engine, ModelError, build, compile_query, rollup_sql

BUILT = "2026-08-31"            # after every row of the shop's subscriptions and tickets
STALE = "2026-03-20"            # built in the middle of the data: the days after it are read from the rows
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["measures"].update({
    "pro_mrr": {"fact": "subscriptions", "agg": "sum", "expr": "mrr", "where": "{plan} = 'pro'"},
    "open_tickets": {"fact": "tickets", "agg": "count"},                                   # read: closing, the end of a day
    "open_at_nine": {"fact": "tickets", "agg": "count", "at": "09:00"},
})
RAW["rollups"] = {
    "subs_daily": {"measures": ["mrr", "subscribers_at_start", "avg_subscriptions", "subscription_days", "earned", "pro_mrr"],
                   "dimensions": ["plan", "country"]},
    "tickets_daily": {"measures": ["open_tickets", "ticket_days", "open_at_nine"], "dimensions": ["country"]},
}
RAW["rollups"]["subs_daily"]["measures"].remove("subscribers_at_start")      # a distinct count: from the rows
RAW["measures"]["mrr_first"] = {"fact": "subscriptions", "agg": "sum", "expr": "mrr", "read": "opening"}
RAW["rollups"]["subs_daily"]["measures"].append("mrr_first")
ROLLED = build(RAW)
# the facts as they stood on the evening of STALE: a row not started yet is absent, one ending later is still open
BEFORE = {"subscriptions": f"(SELECT subscription_id, customer_id, plan, mrr, started_on, CASE WHEN ended_on <= DATE '{STALE}' THEN ended_on END AS ended_on "
                           f"FROM subscriptions WHERE started_on <= DATE '{STALE}')",
          "tickets": f"(SELECT ticket_id, customer_id, opened_at, CASE WHEN CAST(closed_at AS DATE) <= DATE '{STALE}' THEN closed_at END AS closed_at "
                     f"FROM tickets WHERE CAST(opened_at AS DATE) <= DATE '{STALE}')"}


def _target(con, backend):
    return con if backend.other is None else getattr(backend.other, "client", None) or backend.other.con


def _build(backend, target, table: str, sql: str) -> None:
    ddl = Engine(ROLLED, dialect=backend.name, con=target)
    if backend.name != "clickhouse":
        for statement in ddl.dialect.replace_as("TABLE", table, sql):
            ddl._command(statement, target)
        return
    ddl._command(f"DROP TABLE IF EXISTS {table}", target)
    ddl._command(f"CREATE TABLE {table} ENGINE = MergeTree ORDER BY tuple() AS {sql}", target)


@pytest.fixture(scope="module")
def rolled(con, backend):
    """(backend, table names): the rollups built by their own rollup_sql as of BUILT (su_*) and, from the tables as they
    stood then, as of STALE (so_*)."""
    target = _target(con, backend)
    for name in ROLLED.rollups:
        _build(backend, target, f"su_{name}", rollup_sql(ROLLED, name, BUILT, dialect=backend.name))
        _build(backend, target, f"so_{name}", rollup_sql(ROLLED, name, STALE, BEFORE, dialect=backend.name))
    return backend, {name: name for name in ROLLED.rollups}


def _compile(rolled, query: dict, old: bool = False, built: dict | None = None):
    backend, _ = rolled
    prefix, day = ("so", STALE) if old else ("su", BUILT)
    tables = {name: f"{prefix}_{name}" for name in ROLLED.rollups}
    return compile_query(ROLLED, query, tables, backend.name, {name: day for name in ROLLED.rollups} if built is None else built)


def _same(got, want) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}\n{got[:5]}\n{want[:5]}"
    for g, w in zip(got, want):
        for a, b in zip(g, w, strict=True):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def _reads(sql: str, table: str) -> bool:
    return re.search(rf"\b{table}(?: AS)? r\b", sql) is not None


def _rows_of(sql: str, fact: str) -> bool:
    """The statement reads the fact's rows, apart from the first day of its data (lo_<fact>, the minimum of one column;
    lo_<fact>_1 where the dialect numbers the CTEs)."""
    rest = re.sub(rf"lo_{fact}(?:_\d+)? AS \(SELECT .*? FROM {fact}(?: AS)? {fact}\b", "", sql)
    return re.search(rf"\bFROM {fact}(?: AS)? {fact}\b", rest) is not None


# the days of the months of the request up to as_of, and each month's last day read
DAYS = """days AS (SELECT CAST(t AS DATE) AS d FROM range(DATE '2025-12-15', DATE '{as_of}' + INTERVAL 1 DAY, INTERVAL 1 DAY) x(t)),
     months AS (SELECT CAST(date_trunc('month', d) AS DATE) AS m, min(d) AS first, max(d) AS last, count(*) AS n FROM days GROUP BY 1)"""
# a subscription holds at the end of d (and touches d) from started_on until ended_on, not included
HELD = "x.started_on <= {d} AND (x.ended_on IS NULL OR x.ended_on > {d})"
SUBS = "subscriptions x LEFT JOIN customers c USING (customer_id)"


def _monthly(as_of: str, keys: str = "", where: str = "TRUE") -> str:
    """By month (and `keys` of a subscription): MRR at the end and at the start, and the days, per month, by hand."""
    group = "1" + (", 2" if keys else "")
    cols = f"{keys} AS k, " if keys else ""
    return f"""WITH {DAYS.format(as_of=as_of)},
      at_end AS (SELECT mo.m, {cols}sum(x.mrr) AS v, sum(x.mrr) FILTER (WHERE x.plan = 'pro') AS pro FROM months mo
                 JOIN {SUBS} ON {HELD.format(d='mo.last')} WHERE {where} GROUP BY {group}),
      at_start AS (SELECT mo.m, {cols}sum(x.mrr) AS v FROM months mo JOIN {SUBS} ON {HELD.format(d='mo.first - 1')} WHERE {where} GROUP BY {group}),
      held AS (SELECT mo.m, {cols}count(*) AS days, sum(x.mrr * 12 / 365.0) AS earned, count(*) / min(mo.n) AS avg_n
               FROM days JOIN months mo ON mo.m = CAST(date_trunc('month', days.d) AS DATE) JOIN {SUBS} ON {HELD.format(d='days.d')}
               WHERE {where} GROUP BY {group})"""


def test_states_by_month_are_read_from_the_snapshot_and_no_row_of_the_fact_is(rolled, con):
    """MRR at the end and at the start of each month, the average number in force and the days held, from one snapshot: the
    month of as_of up to that day. `first` reads the day before the month, `last` its last day."""
    as_of = "2026-04-20"
    c = _compile(rolled, {"measures": ["mrr", "mrr_first", "avg_subscriptions", "subscription_days", "earned", "pro_mrr"],
                          "by": ["month"], "as_of": as_of})
    want = known(con, as_of).execute(f"""{_monthly(as_of)}
      SELECT h.m, e.v, s.v, h.avg_n, h.days, h.earned, e.pro FROM held h LEFT JOIN at_end e USING (m) LEFT JOIN at_start s USING (m) ORDER BY 1""").fetchall()
    _same(rolled[0].query(c.sql), want)
    assert _reads(c.sql, "su_subs_daily") and not _rows_of(c.sql, "subscriptions"), c.sql
    assert {u.verdict for u in c.rollups} == {"read"}


def test_a_breakdown_and_a_filter_read_the_snapshot_s_dimensions(rolled, con):
    as_of = "2026-04-20"
    c = _compile(rolled, {"measures": ["mrr", "subscription_days"], "by": ["month", "plan"], "filters": {"country": ["DE", "FR"]}, "as_of": as_of})
    where = "c.country IN ('DE', 'FR')"
    want = known(con, as_of).execute(f"""{_monthly(as_of, 'x.plan', where)}
      SELECT h.m, h.k, e.v, h.days FROM held h LEFT JOIN at_end e ON e.m = h.m AND e.k = h.k ORDER BY 1, 2""").fetchall()
    _same(rolled[0].query(c.sql), want)
    assert _reads(c.sql, "su_subs_daily") and not _rows_of(c.sql, "subscriptions")


def test_a_snapshot_built_early_is_completed_by_the_days_after_it_from_the_rows(rolled, con):
    """Built on 20 March, when rows that end later were still open: April, May and the rest of March come from the rows,
    the days up to the 20th from the snapshot; the same numbers as the rows."""
    as_of = "2026-05-09"
    query = {"measures": ["mrr", "mrr_first", "avg_subscriptions", "subscription_days", "earned"], "by": ["month"], "as_of": as_of}
    c = _compile(rolled, query, old=True)
    want = known(con, as_of).execute(f"""{_monthly(as_of)}
      SELECT h.m, e.v, s.v, h.avg_n, h.days, h.earned FROM held h LEFT JOIN at_end e USING (m) LEFT JOIN at_start s USING (m) ORDER BY 1""").fetchall()
    _same(rolled[0].query(c.sql), want)
    assert _reads(c.sql, "so_subs_daily") and _rows_of(c.sql, "subscriptions"), c.sql
    assert "up to 2026-03-20" in str(c.rollups[0])
    # what the snapshot alone would give differs: the data after the day changes the answer
    alone = _compile(rolled, {**query, "as_of": STALE}, old=True)
    assert rolled[0].query(alone.sql) != rolled[0].query(c.sql)


def test_the_moment_of_a_day_is_the_measures_own(rolled, con):
    """Tickets have a time of day: open at the end of a day, open at nine, and touching a day are three different counts."""
    as_of = "2026-03-31"
    c = _compile(rolled, {"measures": ["open_tickets", "open_at_nine", "ticket_days"], "by": ["month"], "as_of": as_of})
    want = known(con, as_of).execute(f"""WITH {DAYS.format(as_of=as_of)},
      e AS (SELECT mo.m, count(*) n FROM months mo JOIN tickets x ON x.opened_at < mo.last + 1
              AND (x.closed_at IS NULL OR x.closed_at >= mo.last + 1) GROUP BY 1),
      nine AS (SELECT mo.m, count(*) n FROM months mo JOIN tickets x ON x.opened_at <= mo.last + INTERVAL 9 HOUR
              AND (x.closed_at IS NULL OR x.closed_at > mo.last + INTERVAL 9 HOUR) GROUP BY 1),
      t AS (SELECT CAST(date_trunc('month', d) AS DATE) m, count(*) n FROM days JOIN tickets x ON x.opened_at < d + 1
              AND (x.closed_at IS NULL OR (x.closed_at > d AND x.closed_at > x.opened_at)) GROUP BY 1)
      SELECT t.m, e.n, nine.n, t.n FROM t LEFT JOIN e USING (m) LEFT JOIN nine USING (m) ORDER BY 1""").fetchall()
    got = rolled[0].query(c.sql)
    _same(got, want)
    assert len({tuple(r[1:]) for r in got}) and any(r[1] != r[2] for r in got) and any(r[1] != r[3] for r in got)
    assert _reads(c.sql, "su_tickets_daily") and not _rows_of(c.sql, "tickets")


@pytest.mark.parametrize("query", [
    {"measures": ["mrr", "earned"], "by": ["week"], "as_of": "2026-04-20"},
    {"measures": ["mrr", "subscription_days"], "by": ["day"], "period": ["2026-02-25", "2026-03-10"], "as_of": "2026-04-20"},
    {"measures": ["mrr@shift(-1, month)", "avg_subscriptions@shift(-1, month)", "mrr_first@shift(1, month)"], "by": ["month"], "as_of": "2026-05-09"},
    {"measures": ["mrr", "avg_subscriptions", "open_tickets"], "by": ["month"], "totals": True, "as_of": "2026-05-09"},
    {"measures": ["mrr", "subscription_days", "open_at_nine"], "by": ["country"], "as_of": "2026-05-09"},
    {"measures": ["mrr", "subscription_days"], "period": ["2026-03-05", "2026-04-10"], "as_of": "2026-05-09"},
    {"measures": ["subscription_days", "mrr@shift(-1, week)"], "by": ["week", "plan"], "as_of": "2026-03-25"},
])
def test_the_same_answer_with_and_without_a_snapshot(rolled, query):
    """Fresh and completed, on every shape of request the snapshot answers: the answer is the rows' one."""
    plain = compile_query(ROLLED, query, dialect=rolled[0].name, rollups={})
    want = rolled[0].query(plain.sql)
    for old in (False, True):
        c = _compile(rolled, query, old=old)
        assert any(u.verdict == "read" for u in c.rollups), [str(u) for u in c.rollups]
        _same(rolled[0].query(c.sql), want)
        assert [n.code for n in said(c.notes, rolled[0])] == [n.code for n in said(plain.notes, rolled[0])]


@pytest.mark.parametrize("query, why", [
    ({"measures": ["subscription_days@last(7, day)"], "by": ["day"], "period": ["2026-03-01", "2026-03-05"]}, "a window over a state"),
    ({"measures": ["mrr"], "by": ["stage_month"]}, "a state by a stage"),
    ({"measures": ["mrr"], "by": ["cohort_month"]}, "cohorts"),
    ({"measures": ["mrr"], "by": ["plan_then"]}, "it has no plan_then"),
])
def test_what_a_snapshot_does_not_answer_is_read_from_the_rows_and_says_why(rolled, query, why):
    query = {**query, "as_of": "2026-04-20"}
    c = _compile(rolled, query)
    assert any(why in str(u) and u.verdict == "not_fit" for u in c.rollups), [str(u) for u in c.rollups]
    _same(rolled[0].query(c.sql), rolled[0].query(compile_query(ROLLED, query, dialect=rolled[0].name, rollups={}).sql))


@pytest.mark.parametrize("rollup, error", [
    ({"measures": ["subscribers"]}, "do not add up"),
    ({"measures": ["subscribed"]}, "do not add up"),
    ({"measures": ["new_subscriptions"]}, "counted on the day they start"),
    ({"measures": ["subscription_age"]}, "only sums and counts add up across rows"),
    ({"measures": ["mrr"], "grain": "month"}, "grain must be day"),
    ({"measures": ["mrr"], "cohort": True}, "not cohorts"),
    ({"measures": ["mrr"], "dimensions": ["plan_then"]}, "dimension of a state"),
])
def test_a_rollup_of_states_that_would_not_give_the_rows_numbers_is_refused(rollup, error):
    raw = copy.deepcopy(RAW)
    raw["rollups"] = {"bad": rollup}
    with pytest.raises(ModelError, match=error):
        build(raw)
