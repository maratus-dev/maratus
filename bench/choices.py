"""A choice of a dialect measured on the test data: requests of the differential test's model, on its tables, run on a
database of the tests with a dialect attribute as it is and changed, best of N, next to what the plan says.

    python bench/choices.py BACKEND NAME=VALUE [--runs 5] [--only TEXT] [--no-load] [--parse]

BACKEND is postgres, pg_duckdb, clickhouse, mssql, trino, oracle or duckdb: the databases of tests/backends.py, reached as
the tests reach them (MARATUS_PG, MARATUS_CH, MARATUS_MSSQL, MARATUS_TRINO, MARATUS_ORACLE, MARATUS_TEST_PREFIX); the tables are copied there first, as the test fixtures do (`--no-load`
when they are). NAME=VALUE is an attribute of the dialect (dialect.py), e.g.

    clickhouse inlines=false      the windows read the answer's rows (g), which read every part again, as before 8 Dec 2026
    postgres hash_same=false      keys joined by IS NOT DISTINCT FROM (a nested loop on PostgreSQL), as before 8 Dec 2026
    postgres fact_rows=inline     the CTE of a fact's rows NOT MATERIALIZED, computed again by each reader
    mssql hash_ctes=false         joins to CTEs as SQL Server plans them (nested loops that compute a CTE again for
                                  every row of the other side), as before 8 Dec 2026
    trino hash_same=false         keys joined by IS NOT DISTINCT FROM (a cross join and a filter on Trino)
    oracle lateral_numbers=false  the days rows hold joined to the 100 000 numbers of __n, as DuckDB writes it
    oracle factored=false --parse --only retail   a long SELECT's repeated expressions written out, as before 9 Dec 2026
    mssql sample_joined=false --only sample       a sample's cut as a semi-join (IN), as before 9 Dec 2026
    mssql cases_joined=false --only "trimmed measure"       the entities a trim leaves out read by IN in a CASE, as before 9 Dec 2026
    mssql edges_as_windows=false --only "trimmed measure"   a trim's edges per group joined on IS NOT DISTINCT FROM, as before 9 Dec 2026
    trino factored=false --only retail            a long SELECT's repeated expressions written out, as before 9 Dec 2026
    mssql marks_joined=false --only watermark     a fact's last day of data read by a scalar subquery, as before 11 Dec 2026
    oracle days_lateral=false --only earned       the days of the calendar's pieces cut from the numbers of __n, as before 11 Dec 2026
    oracle shared_ctes=false --only "nested measure with totals"   each level's CTEs written again, as before 12 Dec 2026
    oracle keys_apart=false --only "fiscal quarter"                the windows' calendar keys merged into their join, as before 12 Dec 2026
    mssql values_listed=false --only bracket      a SELECT per bracket of life, each with its scalar subquery, as before 12 Dec 2026
    mssql union_keys_hashed=false --only bracket  the answer's keys joined to the parts without the hash hint, as before 12 Dec 2026

Each request runs with the dialect as it is ("as is") and changed, alternately, `--runs` times each; the best time of
each is shown. Next to them a measure that does not depend on the load of the machine: on ClickHouse the lines of
EXPLAIN PLAN (each CTE is planned again at every reference) and the time of EXPLAIN alone (the analysis and planning);
on PostgreSQL the rows a join's filter removed (a nested loop compares every pair) and the executions of table scans;
on SQL Server the CPU time and the logical reads of the statement's last run (sys.dm_exec_query_stats); on Trino the
stages (fragments) of the distributed plan, its cross joins and the rows its operators took in; on Oracle the length
of the statement. `--parse` makes every run a first one (a comment of its own in front: Oracle and SQL Server keep a
plan by the statement's text), for a choice that changes the time to parse.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "bench")]
os.environ.setdefault("MARATUS_QUERY_TIMEOUT", "120")

import duckdb
import test_differential as td
from backends import connect
from conftest import DATA, TABLES, Backend
from postgres import nodes

from maratus import Engine
from maratus.dialect import dialect as get_dialect

WINDOWS = ["usd_p90@core@last(1, month)", "visit_size@D30@last(2, week)", "avg_order@ignore(channel, amount)@ignore(segment)@to_date(month)"]
REQUESTS: dict[str, dict[str, Any]] = {
    # three windows, a trim and subtotals: ClickHouse refused it with `period` (error 572) before the windows read its periods
    "three windows, a trim, subtotals, a week of period": {
        "measures": WINDOWS, "by": ["week", "wallet_then", "visit_orders"], "as_of": "2026-05-04", "period": "last 7 days",
        "filters": {"spent": {"between": [0, 0]}, "acq_agency": ["Northwind", "Idle"]}, "formulas": {"f1": "running(orders@big_spender)"},
        "subtotals": ["week"]},
    "the same without period": {
        "measures": WINDOWS, "by": ["week", "wallet_then", "visit_orders"], "as_of": "2026-05-04",
        "filters": {"spent": {"between": [0, 0]}, "acq_agency": ["Northwind", "Idle"]}, "formulas": {"f1": "running(orders@big_spender)"},
        "subtotals": ["week"]},
    "windows and a trimmed window by day and country, no period": {
        "measures": ["revenue@last(7, day)", "orders@no_whales@last(30, day)", "orders"], "by": ["day", "country"], "as_of": "2026-04-30"},
    "windows by month with totals, no period": {
        "measures": ["revenue@last(3, month)", "buyers@to_date(year)", "revenue"], "by": ["month", "country"], "as_of": "2026-04-30", "totals": True},
    # many keys (each order's amount), measures under different conditions: the answer's keys joined to each part's
    "three conditions by amount": {"measures": ["revenue", "orders@completed", "orders@refunded"], "by": ["amount"], "as_of": "2026-04-30"},
    # a distinct count over the days rows hold: the numbers of each row joined from __n or generated (numbers_to)
    "days of subscriptions to date by agency and month, totals": {
        "measures": ["customer_days@total(month)@to_date(week)"], "by": ["acq_agency", "month"], "as_of": "2026-05-31", "anchor": "signup",
        "totals": True, "formulas": {"f1": "new_customers / nullif(first(new_customers), 0)"}},
    "revenue by day, channel and country with @total": {
        "measures": ["revenue", "revenue@total(country)", "spend"], "by": ["day", "channel", "country"], "as_of": "2026-04-30"},
    # a trim in a life window: the CTEs of the trim's cut and of the cohorts, joined to every order (SQL Server: hash_ctes)
    "a trim in a life window by cohort month": {"measures": ["arpu@D7@no_whales", "arpu@D7"], "by": ["cohort_month"], "as_of": "2026-04-30"},
    # a cohort's retail month by a step of life: the period's start copied into its end, each written again (Oracle: factored)
    "nested measures by life month and cohort retail month": {
        "measures": ["median_aov@total(category)", "avg_aov", "spent_day@cheap_d30@period_busy"], "by": ["channel", "life_month", "cohort_retail_month"],
        "as_of": "2026-02-08", "period": "this week", "cohort": ["2026-04-17", "2026-04-24"], "fill": False},
    "orders by life month and cohort retail month": {"measures": ["orders"], "by": ["life_month", "cohort_retail_month"], "as_of": "2026-02-08"},
    # a sample's cut: the sampled keys (an md5 of each customer) joined to the fact's rows (SQL Server: sample_joined)
    "states with windows under a sample, totals": {
        "measures": ["de_days@last(1, fiscal_quarter)", "subscription_days@by(country)@last(1, month)"], "by": ["country", "acq_up"],
        "as_of": "2026-03-11", "sample": 0.5, "totals": True, "fill": False, "subtotals": True},
    # a dimension from a trimmed measure: the entities the trim leaves out, read in a CASE of each customer's row
    # (SQL Server: cases_joined); a trim per group of the answer's keys (SQL Server: edges_as_windows)
    "orders by a dimension from a trimmed measure": {
        "measures": ["orders"], "by": ["kept_orders"], "as_of": "2026-04-17", "period": "last 7 days", "cohort": ["2026-02-04", "2026-05-06"], "fill": False},
    "a trimmed median by a dimension from a trimmed measure and a channel": {
        "measures": ["aov_mix@no_whales"], "by": ["kept_orders", "acq_up"], "as_of": "2026-04-17", "period": "last 7 days",
        "cohort": ["2026-02-04", "2026-05-06"], "fill": False},
    "three measures under a condition on dimensions from measures, by a dimension from a trimmed measure": {
        "measures": ["tips_day", "aov_week@anchor(signup)", "aov_mix@no_whales@aov_band"], "by": ["kept_orders", "acq_up"], "as_of": "2026-04-17",
        "period": "last 7 days", "cohort": ["2026-02-04", "2026-05-06"], "fill": False},
    # a cohort's retail month by a step of life with totals (Trino: factored)
    "subscriptions and trimmed orders by cohort retail month, life week and country, totals": {
        "measures": ["subscribers", "mrr", "orders@no_whales"], "by": ["cohort_retail_month", "life_week", "country"], "as_of": "2026-04-30", "totals": True},
    # a life window and windows on the model whose facts have a watermark: the fact's last day of data read in
    # conditions (SQL Server: marks_joined)
    "a life window and windows by retail week and cohort week, watermarks": {
        "measures": ["tips_each@total(lifecycle_week)@two_paid@to_date(month)", "paid_share@was_big@D30@last(7, day)", "cac@last(1, quarter)"],
        "by": ["retail_week", "cohort_week"], "as_of": "2026-05-10", "filters": {"channel": {"in": ["organic"]}, "visit_aov": [100]}, "totals": True,
        "sort": ["cohort_week", "asc"]},
    # the days of subscriptions by a dimension from a measure next to a median (Oracle: days_lateral)
    "earned and a median by orders in a period": {
        "measures": ["earned", "median_customer@D7@before(2026-02-15)@acq_paid"], "by": ["period_orders"], "as_of": "2026-05-01",
        "period": ["2026-01-17", "2026-04-07"], "sort": "median_customer@D7@before(2026-02-15)@acq_paid", "limit": 6},
    "earned days to date of a fiscal year and a median by quarter, subtotals": {
        "measures": ["median_category@by(country)@last(1, month)", "subscription_days@to_date(fiscal_year)"], "by": ["q1_paid", "around_orders", "quarter"],
        "as_of": "2026-02-17", "period": ["2026-01-05", "2026-03-15"], "subtotals": True},
    # a statement per level of total rows, each repeating the inner statement's CTEs (Oracle: shared_ctes)
    "a nested measure with totals and subtotals": {
        "measures": ["median_aov@capped@aov_band@share(paid)"], "by": ["period_country_buyers", "visit_refunds"], "as_of": "2026-02-28", "anchor": "signup",
        "totals": True, "fill": False, "subtotals": True, "sort": "median_aov@capped@aov_band@share(paid)", "limit": 1, "guards": False},
    # windows by day and the calendar keys of the answer's rows (Oracle: keys_apart)
    "windows of a fiscal quarter by day, subtotals": {
        "measures": ["orders_each@last(1, fiscal_quarter)", "campaigns_per_customer@last(1, fiscal_quarter)"], "by": ["orders_not_vip", "day", "account_hour"],
        "as_of": "2026-04-23", "period": "last 2 months", "totals": True, "subtotals": True},
    # the brackets of life a spine fills and the answer's keys joined to a nested measure's parts (SQL Server:
    # values_listed, union_keys_hashed)
    "a nested median by cohort retail month, life bracket and hour of the account, subtotals": {
        "measures": ["median_aov_status@big_visits_out", "arppu_country@gift_or_paid"], "by": ["cohort_retail_month", "life_bracket", "account_hour"],
        "as_of": "2026-04-08", "totals": True, "subtotals": True},
    "a nested median by cohort month, life bracket and hour of the account": {
        "measures": ["median_aov_status"], "by": ["cohort_month", "life_bracket", "account_hour"], "as_of": "2026-04-08"},
}
MARKED = {"a life window and windows by retail week and cohort week, watermarks"}     # on td.MARKED_MODEL


def parse(value: str) -> Any:
    return {"true": True, "false": False, "none": None}.get(value.lower(), int(value) if value.isdigit() else value)


def measure(b: Backend, sql: str) -> str:
    """What the database's plan says, in numbers that do not depend on the load of the machine."""
    if b.name == "clickhouse":
        t = time.perf_counter()
        lines = b.query("EXPLAIN PLAN " + sql)
        return f"{len(lines)} plan lines, EXPLAIN {time.perf_counter() - t:.2f} s"
    if b.name == "postgres":
        top = b.query("EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + sql)[0][0][0]["Plan"]
        every = nodes(top)
        removed = sum(n.get("Rows Removed by Join Filter", 0) * n.get("Actual Loops", 1) for n in every)
        scans = sum(n.get("Actual Loops", 0) for n in every if "Relation Name" in n)
        return f"{removed:,} rows removed by join filters, {scans} table scans"
    if b.name == "mssql":
        tag = f"/*{uuid.uuid4().hex}*/"
        b.query(f"{tag} {sql}")
        (cpu, reads), = b.query("SELECT qs.last_worker_time / 1000, qs.last_logical_reads FROM sys.dm_exec_query_stats AS qs "
                                f"CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) AS t WHERE t.text LIKE '{tag}%'")
        return f"{cpu:,} ms of CPU, {reads:,} logical reads"
    if b.name == "trino":
        plan = b.query("EXPLAIN (TYPE DISTRIBUTED) " + sql)[0][0]
        analyzed = b.query("EXPLAIN ANALYZE " + sql)[0][0]
        rows = sum(_trino_rows(line) for line in analyzed.splitlines() if "Input:" in line)
        return f"{plan.count('Fragment ')} stages, {plan.count('CrossJoin')} cross joins, {rows:,} rows in"
    if b.name == "oracle":
        return f"{len(sql):,} characters"
    return ""


def _trino_rows(line: str) -> int:
    """The rows of an operator's input in Trino's EXPLAIN ANALYZE: "Input: 5000 rows (24.41kB), ..."."""
    words = line.split("Input:", 1)[1].split()
    return int(words[0]) if words and words[0].isdigit() else 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("backend", choices=["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
    ap.add_argument("choice", help="NAME=VALUE: an attribute of the dialect")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--only", help="the requests whose name contains this text")
    ap.add_argument("--no-load", dest="load", action="store_false")
    ap.add_argument("--parse", action="store_true", help="every run a first one: the statement parsed again")
    a = ap.parse_args()
    name, _, value = a.choice.partition("=")
    changed = get_dialect(a.backend)
    if not hasattr(changed, name):
        raise SystemExit(f"the dialect has no {name}")
    setattr(changed, name, parse(value))
    duck = duckdb.connect()
    duck.execute(DATA)
    duck.execute(td.DIRT)
    for t in td.DIRTY:
        duck.execute(f"CREATE OR REPLACE TABLE d_{t} AS SELECT * FROM {t}")
    other = connect(a.backend) if a.backend != "duckdb" else None
    if a.backend != "duckdb" and other is None:
        raise SystemExit(f"{a.backend} is not reachable")
    b = Backend(a.backend, duck, other)
    tables = {t: "d_" + t for t in td.DIRTY} if other else {}
    if other and a.load:
        b.load(TABLES)
        b.load(td.DIRTY, prefix="d_")
    print(f"{a.backend}: as is ({name} = {getattr(get_dialect(a.backend), name)!r}) against {name} = {getattr(changed, name)!r}, best of {a.runs}")
    for label, req in REQUESTS.items():
        if a.only and a.only not in label:
            continue
        model = td.MARKED_MODEL if label in MARKED else td.DIFF_MODEL
        sqls = {k: Engine(model, tables=tables, dialect=d).compile(req).sql for k, d in (("as is", get_dialect(a.backend)), ("changed", changed))}
        best: dict[str, float] = {}
        rows: dict[str, list[Any]] = {}
        failed: dict[str, str] = {}
        for _ in range(a.runs):
            for k, sql in sqls.items():
                if k in failed:
                    continue
                t = time.perf_counter()
                try:
                    fresh = f"/* {uuid.uuid4().hex} */ {sql}" if a.parse else sql
                    rows[k] = sorted(repr(tuple(round(v, 6) if isinstance(v, float) else v for v in r)) for r in b.query(fresh))   # sums added in another order
                except Exception as e:  # noqa: BLE001 — what the database says is the outcome
                    failed[k] = (str(e).strip().splitlines() or [type(e).__name__])[0][:160]
                    continue
                best[k] = min(best.get(k, float("inf")), time.perf_counter() - t)

        shown = {k: f"FAILED {failed[k]}" if k in failed else f"{best[k]:.3f} s ({measure(b, sqls[k])})" for k in sqls}
        same = "" if failed or rows["as is"] == rows["changed"] else "  ROWS DIFFER"
        print(f"{label}:\n    as is    {shown['as is']}\n    changed  {shown['changed']}{same}", flush=True)


if __name__ == "__main__":
    main()
