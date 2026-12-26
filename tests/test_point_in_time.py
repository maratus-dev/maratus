"""Point in time: a request as of a past day is the same request asked of the tables without their rows dated after
that day (SEMANTICS section 2: `as_of` is the last complete day, no row after it is read).

Each request the differential test's generators draw is asked twice on DuckDB, of the dirty tables and of copies of
them that hold no row dated after its `as_of`, and the two answers must be the same rows: nothing that came later
reaches an answer, whatever looks at other rows of a table (the row before and after, the end the next row gives, a
first or last value, a lifecycle, a funnel, a dimension from a measure, a visit's own measures). The engine is held to
itself here; that the rows up to `as_of` are counted right is the differential test's part (tests/reference/).

A table loses the rows that are after `as_of` for every fact that reads it (its `date` or `from`, as a day of the
fact's zone); a row without a date stays. A row kept loses the dates it was given later that are after `as_of` (20 Dec
2026, review R1): the end of a fact of intervals (`to`) and another date a measure follows (`date: refunded`) are
blanked, as a database loaded on that day has them: an end after it is still open, a refund after it not made yet.
Until then the copies kept those dates, so a state or an end shifted forward that read days after `as_of` read the same
ends in both and passed. A request that reads such a column as a value (`closing_tickets` counts `closed_at`: a column
given after the row's date, read as it is now) is compared with copies that keep it. Not cut: a table read as a dimension table too (the customers: the facts
`customers` and `signups` read the entity's table, whose columns are read as they are now), and a fact the engine
derives from another (`changes`: it follows its tags) and tables made of others (groups of a fact's rows, a union, whose copies follow their
sources; a request that reads one given by a SELECT is left out: as_of does not reach inside, and the note SQL_AS_OF_NOW says it). The model has no watermark: a fact's own last day of data would
be another day on the copies.

    DIFFTEST=quick pytest tests/test_point_in_time.py      # 20 requests while iterating; 150 in the full profile
    DIFFTEST=nightly pytest -n auto -m "not database"   # 2000 requests, shrinking on DuckDB
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re

import pytest
from conftest import rows_of
from drawn_parts import parts, run_part
from hypothesis import strategies as st
from test_differential import (  # noqa: F401 — `dirty` is a fixture
    DIFF_MODEL,
    EXAMPLES,
    dirty,
    nested_requests,
    order,
    requests,
    same,
    triangle_requests,
    window_requests,
)

from maratus import Engine, ModelError, QueryError

CUT_KEYS = ("sort", "sort_groups", "limit")      # rows tied to a sum's last bit may swap between two readings of other rows


def dated() -> dict[str, list[str]]:
    """Table -> for each fact that reads it, the SQL of the day its rows are dated on; only the tables every reader of
    which is such a fact (no key to join it by, no fact without a date on it)."""
    found: dict[str, list[str]] = {}
    for f in DIFF_MODEL.facts.values():
        if f.of is not None or f.changes is not None:
            continue
        if f.table in DIFF_MODEL.groups or f.table in DIFF_MODEL.queries:       # made of a fact's rows or by a SELECT: it follows the tables it reads
            continue
        if f.table in DIFF_MODEL.unions:                                       # a part's rows are on the day its own table's rows are, the facts of which cut them
            assert all(p.table in {g.table for g in DIFF_MODEL.facts.values() if g.date} for p in DIFF_MODEL.unions[f.table].parts), f.table
            continue
        day = f"CAST({f'timezone({f.zone!r}, {f.date})' if f.date in f.zoned else f.date} AS DATE)" if f.date else ""
        found.setdefault(f.table, []).append(day)
    return {t: days for t, days in found.items() if all(days) and DIFF_MODEL.tables.get(t) is None}


DATED = dated()


def later() -> dict[str, dict[str, str]]:
    """Table (of DATED) -> its columns that a row is given on a later day than its own date, as the engine reads them as
    dates: the end of a fact of intervals (`to`, `last_day`) and a fact's other `dates` (`date: refunded`) -> the SQL of the
    day such a value is on. A database loaded on a day has none of them after it yet: an end after it is still open."""
    found: dict[str, dict[str, str]] = {}
    for f in DIFF_MODEL.facts.values():
        if f.table not in DATED:
            continue
        cols = [*([f.end] if f.end and f.until in ("to", "last_day") else []), *(c for _, c in f.dates)]
        for c in cols:
            if re.fullmatch(r"[A-Za-z_]\w*", c):
                found.setdefault(f.table, {})[c] = f"CAST({f'timezone({f.zone!r}, {c})' if c in f.zoned else c} AS DATE)"
    return found


LATER = later()


def _texts(x: object) -> list[str]:
    """Every string a model object holds (its SQL, the measures and dimensions it names)."""
    if isinstance(x, str):
        return [x]
    if isinstance(x, (tuple, list, frozenset, set)):
        return [s for y in x for s in _texts(y)]
    if isinstance(x, dict):
        return [s for k, v in x.items() for s in (*_texts(k), *_texts(v))]
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        return [s for f in dataclasses.fields(x) for s in _texts(getattr(x, f.name))]
    return []


def _word(name: str, texts: list[str]) -> bool:
    return any(re.search(rf"(?<![\w.]){re.escape(name)}(?!\w)", t) for t in texts)


def reads_later() -> frozenset[str]:
    """The names of the measures, dimensions and modifiers that read a column of LATER as a value (not as their own date):
    `closing_tickets` counts `closed_at`, which SEMANTICS section 2 reads as it is now (a column a row is given after its
    date, an end date read in an expression), so a copy with it blanked is not that request's table on the day; the measures
    of a fact whose own date is SQL over one (`settled`: the day of the refund, else of the order); and what names one of them."""
    columns = {c for cols in LATER.values() for c in cols}
    own = {(n, DIFF_MODEL.facts[x.fact].date) for n, x in DIFF_MODEL.measures.items() if x.fact and DIFF_MODEL.facts[x.fact].of}   # date: refunded
    objects = {**DIFF_MODEL.measures, **DIFF_MODEL.dimensions, **DIFF_MODEL.modifiers}
    texts = {n: _texts(x) for n, x in objects.items()}
    found = {n for n in objects for c in columns if (n, c) not in own and _word(c, texts[n])}
    made = {f.name for f in DIFF_MODEL.facts.values() if any(d and not d.isidentifier() and _word(c, [d]) for d in (f.date, f.time) for c in columns)}
    found |= {n for n, x in DIFF_MODEL.measures.items() if x.fact and {x.fact, DIFF_MODEL.facts[x.fact].of} & made}
    while more := {n for n in objects if n not in found and any(_word(m, texts[n]) for m in found)}:
        found |= more
    return frozenset(found)


READS_LATER = reads_later()
COPIES: dict[tuple[dt.date, bool], dict[str, str]] = {}
COPIED: list = []                 # the connection the copies are in: a worker may build the fixture again, on another one


def cut(con, day: dt.date, ends: bool = True) -> dict[str, str]:
    """Model table -> its copy in `con` without the rows dated after `day`, and with `ends`, without the later dates of
    a row that are after it (LATER, blanked: not known on that day); made once per day."""
    if not COPIED or COPIED[0] is not con:
        COPIES.clear()
        COPIED[:] = [con]
    if (day, ends) not in COPIES:
        names = {t: f"pit_{day:%Y%m%d}{'' if ends else '_kept'}_{t}" for t in DATED}
        for t, days in DATED.items():
            after = " AND ".join(f"{d} > DATE '{day}'" for d in dict.fromkeys(days))
            blank = [f"CASE WHEN {d} > DATE '{day}' THEN NULL ELSE {c} END AS {c}" for c, d in LATER.get(t, {}).items()] if ends else []
            cols = f"* REPLACE ({', '.join(blank)})" if blank else "*"
            con.execute(f"CREATE OR REPLACE TABLE {names[t]} AS SELECT {cols} FROM {t} WHERE ({after}) IS NOT TRUE")
        COPIES[(day, ends)] = names
    return COPIES[(day, ends)]


def test_the_copies_lose_rows_of_every_dated_fact_table(dirty):  # noqa: F811
    """The property has something to hold: the tables cut are the facts' own, and a copy as of a day inside the data
    is smaller than its table."""
    assert {"orders", "ad_spend", "events", "events_tz", "subscriptions", "tickets", "wallet", "fx_rates", "price_tags"} <= set(DATED)
    assert "customers" not in DATED and "plans" not in DATED
    copies = cut(dirty, dt.date(2026, 2, 10))
    for t, name in copies.items():
        before, after = (dirty.execute(f"SELECT count(*) FROM {n}").fetchone()[0] for n in (t, name))
        assert 0 < after < before, (t, before, after)


def holds(con, req: dict) -> None:
    """The request's rows over the tables as they are and over their copies cut at its as_of are the same."""
    req = {k: v for k, v in req.items() if k not in CUT_KEYS}
    try:
        now = Engine(DIFF_MODEL).compile(req)
    except (QueryError, ModelError):
        return                          # refused: nothing to compare (the differential test checks the refusal)
    if any(n.code == "SQL_AS_OF_NOW" for n in now.notes):
        return                          # a table given by a SELECT is read as it is now, which the answer says
    ends = not any(_word(n, [json.dumps(req)]) for n in READS_LATER)     # an end read as a value is read as it is now
    then = Engine(DIFF_MODEL, tables=cut(con, dt.date.fromisoformat(req["as_of"]), ends)).compile(req)
    width, flags = len(req["by"]), len(now.flags)
    got, want = (order(rows_of(con, c.sql), width, flags) for c in (now, then))
    assert len(got) == len(want), f"rows: {len(got)} with the rows after as_of in the tables, {len(want)} without them\n{req}\n{now.sql}"
    for g, w in zip(got, want):
        assert all(same(a, b) for a, b in zip(g, w)), f"\nwith the rows after as_of: {g}\nwithout them:              {w}\n{req}\n{now.sql}"


# requests found failing once
CASES: list[dict] = [
    # review of 16 Dec 2026, finding A2: a plain measure counted the rows after as_of, the shifted one next to it did not
    {"measures": ["revenue", "revenue@shift(-1, month)", "revenue@delta(-1, month)"], "by": ["month"], "as_of": "2026-02-10"},
    # a measure on its rows' other date, the row before a row, a state held until the next row, a first value, a visit's own measure
    {"measures": ["refunded_amount", "price_cuts", "avg_price", "balance"], "by": ["first_channel"], "as_of": "2026-02-20"},
    {"measures": ["orders", "revenue@shift(1, month)", "subscribers"], "by": ["visit_orders", "lifecycle_month"], "as_of": "2026-03-05"},
    # review R1 of 20 Dec 2026, finding 1: a state and an `end` shifted forward read the days after as_of (the close of
    # 31 March, the ends of 21-31 March in February's row as of 20 March)
    {"measures": ["subscribers@shift(1, month)", "subscribers", "mrr@shift(1, month)", "ended_subscriptions@shift(1, month)", "ended_subscriptions",
                  "new_subscriptions@shift(1, month)"], "by": ["month"], "as_of": "2026-03-20"},
    {"measures": ["open_tickets_before@shift(1, month)", "tickets_opened@shift(1, month)", "tickets_closed@shift(1, month)", "open_tickets@shift(1, month)"],
     "by": ["month"], "as_of": "2026-03-20"},
    # a fact dated by SQL over a date the row is given later (the refund's day, else the order's): read as it is now, as such a column in any
    # expression (SEMANTICS section 2), so an order refunded after as_of is a row of its refund's day; beside sessions of instants, which cut nothing wrong
    {"measures": ["settled_n", "day_sittings", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10", "timezone": "America/New_York", "totals": True},
    {"measures": ["settled_amount", "sittings", "day_sittings"], "by": ["week"], "filters": {"sitting_steps": {"gt": 1}}, "as_of": "2026-03-20"},
]


@pytest.mark.parametrize("shard", range(parts(EXAMPLES, len(CASES))))
def test_an_answer_as_of_a_day_reads_nothing_dated_after_it(dirty, shard):  # noqa: F811
    def run(con, req):
        holds(con, req)
    run_part(run, "test_an_answer_as_of_a_day_reads_nothing_dated_after_it", st.one_of(requests(), window_requests(), triangle_requests(), nested_requests()), CASES, EXAMPLES, shard, parts(EXAMPLES, len(CASES)), dirty)
