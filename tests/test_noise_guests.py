"""Rows without an entity that two instances of a measure read (SEMANTICS section 12, Noise): one draw in both where the fact's table has a key to know them by. The intervals
are computed here from the units, each a person or a guest's ad: the variance of g is the sum over them of (g's slope along each part times the unit's part) squared."""
from __future__ import annotations

import math

import duckdb
import pytest
import yaml

from maratus import Engine, build
from maratus.dialect import DIALECTS

# (ad, person, shop, season, cost): 40 ads of guests, 60 of 15 people of whom some have both seasons
ADS = [(n, None if n < 40 else n % 15, "ab"[n % 3 == 0], "summer" if n % 5 < 3 else "winter", 1 + n % 4) for n in range(100)]
Z = 1.959963984540054
AS_OF = {"as_of": "2026-01-06"}


def raw(table: str = "ads", key: str = "key: ad", **fact: object) -> dict:
    out = yaml.safe_load(f"""
name: guests
tables: {{{table}: {{{key}}}}}
entity: {{table: people, key: id, anchor: joined}}
facts: {{ads: {{table: {table}, date: day, entity: person}}, visits: {{date: day, entity: person}}}}
dimensions: {{season: {{table: {table}}}, shop: {{table: {table}}}}}
modifiers: {{summer: {{filters: {{season: summer}}}}, no_top1: {{trim: {{measure: ads, drop_largest: 1}}}}}}
measures: {{ads: {{fact: ads, agg: count}}, cost: {{fact: ads, agg: sum, expr: cost}}, avg_cost: {{fact: ads, agg: avg, expr: cost}}, visits: {{fact: visits, agg: count}}}}
""")
    out["facts"]["ads"] |= fact
    return out


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("CREATE TABLE people AS SELECT i AS id, DATE '2026-01-01' AS joined FROM range(15) t(i); CREATE TABLE visits AS SELECT i % 15 AS person, DATE '2026-01-05' AS day FROM range(40) t(i)")
    c.execute("CREATE TABLE ads (ad INTEGER, person INTEGER, shop TEXT, season TEXT, cost INTEGER, day DATE)")
    c.executemany("INSERT INTO ads VALUES (?, ?, ?, ?, ?, DATE '2026-01-05')", ADS)
    c.execute("CREATE TABLE all_guests AS SELECT ad, CAST(NULL AS INTEGER) AS person, shop, 'summer' AS season, cost, day FROM ads; CREATE TABLE no_guests AS SELECT * FROM ads WHERE person IS NOT NULL")
    yield c
    c.close()


def ends(engine: Engine, formula: str, **q: object) -> list[tuple]:
    return [tuple(r) for r in engine.run({"measures": ["m"], "formulas": {"m": formula}, "intervals": True, **AS_OF, **q}).rows]


def by_hand(parts: list, value, slopes) -> tuple[float, float, float]:
    """The value and its interval from the units: `parts`, functions of an ad (one number each part adds up); `slopes`, of g along each part's total."""
    totals = [sum(p(a) for a in ADS) for p in parts]
    units: dict[object, float] = {}
    for a in ADS:
        unit = ("guest", a[0]) if a[1] is None else a[1]
        units[unit] = units.get(unit, 0) + sum(s * p(a) for s, p in zip(slopes(*totals), parts, strict=True))
    half = Z * math.sqrt(sum(x * x for x in units.values()))
    return value(*totals), value(*totals) - half, value(*totals) + half


SUMMER, ONE = lambda a: a[3] == "summer", lambda a: 1
CASES = {
    "ads@summer / ads": ([SUMMER, ONE], lambda s, n: s / n, lambda s, n: (1 / n, -s / n**2)),
    "ads@summer + ads": ([SUMMER, ONE], lambda s, n: s + n, lambda s, n: (1, 1)),
    "cost@summer / cost": ([lambda a: SUMMER(a) * a[4], lambda a: a[4]], lambda s, n: s / n, lambda s, n: (1 / n, -s / n**2)),
    "ads@last(1, day) / ads@last(3, day)": ([ONE, ONE], lambda s, n: s / n, lambda s, n: (1 / n, -s / n**2)),
}


@pytest.mark.parametrize("formula", CASES)
def test_a_guests_row_is_one_draw_in_every_part_that_reads_it(con, formula):
    """As two units a guest's ad gave the summer's share of the ads 0.41 to 0.79 for 0.44 to 0.76, and a window over the same rows an interval though it cannot move."""
    at = {"by": ["day"], "period": ["2026-01-05", "2026-01-05"], "fill": False} if "last" in formula else {}
    (row,), want = ends(Engine(build(raw()), con=con), formula, **at), by_hand(*CASES[formula])
    assert row[-3:] == pytest.approx(want, abs=1e-9)


def test_the_share_of_a_whole_and_the_bootstrap(con):
    """The ads of shop b among all: the row's part is in the whole too. Where every ad is a guest's and of the summer, the ratio is 1 in every draw, by either method."""
    share = {r[0]: r[1:4] for r in ends(Engine(build(raw()), con=con), "ads / ads@total", by=["shop"])}
    assert share["b"] == pytest.approx(by_hand([lambda a: a[2] == "b", ONE], lambda s, n: s / n, lambda s, n: (1 / n, -s / n**2)), abs=1e-9)
    engine = Engine(build(raw("all_guests")), con=con)
    assert ends(engine, "ads@summer / ads") == [(1, 1, 1)] == ends(engine, "ads@summer / ads", intervals={"bootstrap": 100})
    row, = ends(engine, "ads@summer + ads")
    assert row == pytest.approx((200, 200 - Z * 20, 200 + Z * 20), abs=1e-9)             # 100 units of 2


def test_the_units_keep_their_own_keys_where_no_row_lacks_one(con):
    """The profile found no guest, or the model says there is none, or one part reads them: the statement is the one without names. Beside another fact all units are texts."""
    def named(model: dict, formula: str = "ads@summer / ads", con=con) -> bool:
        return "~" in Engine(build(model), con=con).compile({"measures": ["m"], "formulas": {"m": formula}, "intervals": True, **AS_OF}).sql
    assert named(raw()) and named(raw(), con=None)
    assert not named(raw("no_guests")) and not named(raw(not_null="person"), con=None) and not named(raw(), "cost / ads") and not named(raw(), "ads@summer@no_top1 / ads")
    row, = ends(Engine(build(raw()), con=con), "ads@summer / ads + 0 * visits")
    assert row == pytest.approx(ends(Engine(build(raw()), con=con), "ads@summer / ads")[0], abs=1e-9)
    for name in DIALECTS:
        assert Engine(build(raw()), dialect=name).sql({"measures": ["m"], "formulas": {"m": "ads@summer / ads"}, "by": ["shop"], "intervals": True, **AS_OF})


def test_a_table_without_a_key_says_what_the_interval_holds(con):
    def said(model: dict, formula: str) -> list[str]:
        return [str(n) for n in Engine(build(model), con=con).run({"measures": ["m"], "formulas": {"m": formula}, "intervals": True, **AS_OF}).notes if "have no people" in str(n)]
    note, = said(raw(key=""), "ads@summer / ads")
    assert "40 rows of ads have no people (by the data profile), and ads has no `key`" in note
    note, = said(raw(), "ads@no_top1 / ads")
    assert "a trim or a cap knows its units by the entity's key alone" in note
    assert not said(raw(key=""), "cost / ads") and not said(raw(), "ads@summer / ads") and not said(raw("no_guests", key=""), "ads@summer / ads")
