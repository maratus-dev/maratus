"""Subtotals over every subset of `by` (`"subtotals": "cube"`) and over chosen subsets (a list of them): SQL's CUBE and
GROUPING SETS (Gray et al. 1996), each level the request by its keys, counted again (SEMANTICS section 5). Every
reference is written by hand against the raw tables, with GROUP BY CUBE, GROUPING SETS or the same levels stacked."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, QueryError, build
from maratus.dialect import DIALECTS

AS_OF = "2026-03-20"
ROWS = """SELECT cu.country c, ca.channel ch, o.status s, o.amount a, o.tip tp, o.customer_id u
          FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id"""


def test_a_cube_counts_every_subset_again_and_tells_all_from_empty(check, engine):
    """By country and channel, a cube: the rows, a subtotal per country, a row per channel over every country (the
    totals by columns of a pivot table) and the totals row. Distinct buyers and the average order are counted again in
    each, never summed: a buyer of both channels is one buyer of the country, and the average order of a channel is not
    the average of its countries'. The customers without a country are a group of their own (country empty,
    is_total_country false), told from the rows that add every country up."""
    got = check({"measures": ["revenue", "buyers", "aov"], "by": ["country", "channel"], "subtotals": "cube", "totals": True},
                f"""WITH o AS ({ROWS})
                    SELECT c, ch, sum(a), count(DISTINCT u), sum(a) / count(*), grouping(c) = 1 gc, grouping(ch) = 1 gch, grouping(c, ch) = 3 t
                    FROM o GROUP BY CUBE (c, ch) ORDER BY gc, c NULLS LAST, gch, ch NULLS LAST""")
    columns = engine.compile({"measures": ["revenue"], "by": ["country", "channel"], "subtotals": "cube", "totals": True}).columns
    assert columns[-3:] == ("is_total_country", "is_total_channel", "is_total")
    empty = [r for r in got if r[0] is None and not r[5]]                          # the customers without a country
    across = [r for r in got if r[5] and not r[6]]                                 # every country added up, a row per channel
    assert empty and len(across) == 2 and [r[1] for r in across] == ["organic", "paid"]
    for row in across:
        under = [r for r in got if r[1] == row[1] and not r[5] and not r[6]]
        assert row[2] == pytest.approx(sum(r[2] for r in under))               # revenue adds up
        assert row[4] != pytest.approx(sum(r[4] for r in under) / len(under))   # the average order is not the rows' average
    for row in [r for r in got if r[6] and not r[5]]:                          # a country's subtotal over both channels
        assert row[3] < sum(r[3] for r in got if r[0] == row[0] and not r[5] and not r[6])      # summed, the buyers would be too many


def test_a_cube_of_plain_sums_is_one_scan_by_grouping_sets(check, engine):
    """Sums and counts of one scan over three keys: the seven levels of the cube come from that scan (GROUPING SETS),
    the totals row flagged where every key is added up."""
    request = {"measures": ["revenue", "orders", "aov", "tips"], "by": ["country", "channel", "status"], "subtotals": "cube", "totals": True}
    check(request, f"""WITH o AS ({ROWS})
                       SELECT c, ch, s, sum(a), count(*), sum(a) / count(*), sum(tp), grouping(c) = 1 gc, grouping(ch) = 1 gch, grouping(s) = 1 gs,
                              grouping(c, ch, s) = 7 t
                       FROM o GROUP BY CUBE (c, ch, s) ORDER BY gc, c NULLS LAST, gch, ch NULLS LAST, gs, s NULLS LAST""")
    assert "GROUPING SETS" in engine.compile(request).sql
    assert "GROUPING SETS" not in engine.compile({**request, "measures": ["revenue", "buyers"]}).sql      # a distinct count: a statement per level


def test_chosen_subsets_are_grouping_sets(check):
    """A list of subsets: the rows by channel alone and by country and status, then the totals row; a flag for each key
    some subset adds up. Buyers are counted again per subset (a statement per level)."""
    check({"measures": ["buyers", "revenue"], "by": ["country", "channel", "status"], "subtotals": [["channel"], ["status", "country"]], "totals": True},
          f"""WITH o AS ({ROWS})
              SELECT c, ch, s, count(DISTINCT u), sum(a), grouping(c) = 1 gc, grouping(ch) = 1 gch, grouping(s) = 1 gs, grouping(c, ch, s) = 7 t
              FROM o GROUP BY GROUPING SETS ((c, ch, s), (ch), (c, s), ()) ORDER BY gc, c NULLS LAST, gch, ch NULLS LAST, gs, s NULLS LAST""")


def test_a_cube_ranks_outliers_and_takes_a_median_again_in_each_subset(check):
    """A trim and a median per customer, by acquisition channel and country: the outliers of a channel's subtotal are
    ranked among the channel's customers, those of a country's row over every channel among the country's customers,
    and the median is that of each subset's customers. `sort` orders the countries within each channel and in the rows
    over every channel."""
    level = """s{n} AS (SELECT {keys}, customer_id, sum(amount) AS s FROM r GROUP BY ALL),
               q{n} AS (SELECT {keys}, quantile_cont(s, 0.99) AS q FROM s{n} GROUP BY ALL),"""
    rows = """SELECT {out}, sum(s{n}.s) FILTER (WHERE s{n}.s <= q{n}.q), median(s{n}.s), {flags}
              FROM s{n} JOIN q{n} ON {on} GROUP BY {keys}"""
    on = lambda n, keys: " AND ".join(f"q{n}.{k} IS NOT DISTINCT FROM s{n}.{k}" for k in keys) if keys else "true"
    parts = [(1, ["ac", "c"], "s1.ac, s1.c", "false, false, false"), (2, ["ac"], "s2.ac, NULL", "false, true, false"),
             (3, ["c"], "NULL, s3.c", "true, false, false")]
    check({"measures": ["revenue@no_whales", "median_customer"], "by": ["acq_channel", "country"], "subtotals": "cube", "totals": True,
           "sort": "revenue@no_whales"},
          f"""WITH r AS (SELECT a.channel AS ac, cu.country AS c, o.customer_id, o.amount FROM orders o JOIN customers cu USING (customer_id)
                         LEFT JOIN campaigns a ON a.campaign_id = cu.acq_campaign_id),
                  {' '.join(level.format(n=n, keys=', '.join(keys)) for n, keys, _, _ in parts)}
                  s4 AS (SELECT customer_id, sum(amount) AS s FROM r GROUP BY ALL),
                  q4 AS (SELECT quantile_cont(s, 0.99) AS q FROM s4)
             SELECT * FROM (
                 {' UNION ALL '.join(rows.format(n=n, out=out, flags=flags, on=on(n, keys), keys=', '.join(f's{n}.{k}' for k in keys)) for n, keys, out, flags in parts)}
                 UNION ALL SELECT NULL, NULL, sum(s4.s) FILTER (WHERE s4.s <= q4.q), median(s4.s), true, true, true FROM s4, q4
             ) x(ac, c, rev, med, gac, gc, t)
             ORDER BY gac, ac NULLS LAST, gc, rev DESC NULLS LAST, c NULLS LAST""", notes=1)


def test_a_cube_of_a_state_reads_it_on_one_day_where_the_month_is_added_up(check, engine):
    """Subscribers by country and month: the rows over every country are the state at the end of each month (counted
    again, a subscriber of two countries once), the subtotal of a country and the totals row the state on as_of, never
    a sum over the months; a note names the day."""
    holds = "s.started_on <= {d} AND (s.ended_on IS NULL OR s.ended_on > {d})"
    months = f"(VALUES (DATE '2026-02-01', DATE '2026-02-28'), (DATE '2026-03-01', DATE '{AS_OF}')) d(m, e)"
    request = {"measures": ["subscribers"], "by": ["country", "month"], "period": ["2026-02-01", "2026-03-31"], "subtotals": "cube", "totals": True,
               "as_of": AS_OF}
    got = check(request, f"""SELECT * FROM (
                    SELECT cu.country, d.m, count(DISTINCT s.customer_id), false gc, false gm, false t
                    FROM subscriptions s LEFT JOIN customers cu USING (customer_id) CROSS JOIN {months}
                    WHERE {holds.format(d='d.e')} GROUP BY 1, 2
                    UNION ALL SELECT cu.country, NULL, count(DISTINCT s.customer_id), false, true, false
                    FROM subscriptions s LEFT JOIN customers cu USING (customer_id) WHERE {holds.format(d=f"DATE '{AS_OF}'")} GROUP BY 1
                    UNION ALL SELECT NULL, d.m, count(DISTINCT s.customer_id), true, false, false
                    FROM subscriptions s CROSS JOIN {months} WHERE {holds.format(d='d.e')} GROUP BY 2
                    UNION ALL SELECT NULL, NULL, count(DISTINCT s.customer_id), true, true, true
                    FROM subscriptions s WHERE {holds.format(d=f"DATE '{AS_OF}'")})
                ORDER BY gc, 1 NULLS LAST, gm, 2""", notes=["STATE_DAY", "STATE_DAY"])
    months_over_countries = [r for r in got if r[3] and not r[4]]
    assert len(months_over_countries) == 2 and got[-1][2] == months_over_countries[-1][2]      # March over every country is the state on as_of
    assert got[-1][2] < sum(r[2] for r in months_over_countries)                              # not a sum over the months
    notes = engine.compile(request).notes
    assert "the subtotal rows" in notes[0] and "the totals row" in notes[1] and all(AS_OF in n for n in notes)


def test_a_limit_with_a_cube_keeps_the_subtotals_of_the_rows_shown(check):
    """`limit` counts the rows of the breakdown (sorted by revenue within each country): both rows of DE and one of FR.
    A subtotal row stays while a row it adds up is shown: DE's and FR's (FR's still adds up its row past the limit), the
    row of each channel over every country (both have a row shown), and the totals row."""
    got = check({"measures": ["revenue", "buyers"], "by": ["country", "channel"], "subtotals": "cube", "totals": True, "sort": "revenue", "limit": 3},
                f"""WITH o AS ({ROWS}),
                         b AS (SELECT c, ch, sum(a) r, count(DISTINCT u) n FROM o GROUP BY 1, 2),
                         k AS (SELECT *, row_number() OVER (ORDER BY c NULLS LAST, r DESC) i FROM b),
                         shown AS (SELECT * FROM k WHERE i <= 3)
                    SELECT * FROM (
                      SELECT c, ch, r, n, false gc, false gch, false t FROM shown
                      UNION ALL SELECT c, NULL, sum(a), count(DISTINCT u), false, true, false FROM o WHERE c IN (SELECT c FROM shown) GROUP BY 1
                      UNION ALL SELECT NULL, ch, sum(a), count(DISTINCT u), true, false, false FROM o WHERE ch IN (SELECT ch FROM shown) GROUP BY 2
                      UNION ALL SELECT NULL, NULL, sum(a), count(DISTINCT u), true, true, true FROM o)
                    ORDER BY gc, c NULLS LAST, gch, r DESC, ch NULLS LAST""")
    assert [(r[0], r[1]) for r in got] == [("DE", "organic"), ("DE", "paid"), ("DE", None), ("FR", "organic"), ("FR", None),
                                           (None, "organic"), (None, "paid"), (None, None)]


def test_a_level_without_a_merged_key_has_no_merged_row(con):
    """With the model's min_group a level merges its own small groups; the level by month alone (every country added
    up) has no dimension to merge, so is_other is false there and every month has its buyers. Before 21 Dec 2026 such a
    level (along `by` too: by month and country, a subtotal per month) read a column is_other its statement had not."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    merging = Engine(build({**raw, "min_group": "buyers >= 60"}), con=con)
    period = ["2026-01-01", "2026-02-28"]
    rows = merging.run({"measures": ["buyers"], "by": ["country", "month"], "subtotals": "cube", "totals": True, "period": period, "as_of": AS_OF}).dicts()
    months = [(r["month"], r["buyers"], r["is_other"]) for r in rows if r["is_total_country"] and not r["is_total"]]
    want = con.execute("""SELECT CAST(date_trunc('month', order_date) AS DATE), count(DISTINCT customer_id), false FROM orders
                          WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28' GROUP BY 1 ORDER BY 1""").fetchall()
    assert months == want
    along = merging.run({"measures": ["buyers"], "by": ["month", "country"], "subtotals": ["month"], "period": period, "as_of": AS_OF}).dicts()
    assert [(r["month"], r["buyers"], r["is_other"]) for r in along if r["is_total_country"]] == want


def test_subsets_along_by_are_the_subtotals_along_it(engine):
    """A list of subsets that are prefixes of `by` is the subtotals along `by`: the same statement."""
    along = {"measures": ["buyers"], "by": ["country", "channel", "status"], "totals": True}
    assert engine.compile({**along, "subtotals": [["country", "channel"], ["country"]]}).sql == engine.compile({**along, "subtotals": True}).sql


def test_a_cube_compiles_on_every_dialect_with_a_statement_per_level_where_grouping_sets_cannot_serve():
    """Seven dialects: GROUPING SETS where its () gives the totals row over no rows; on Oracle and SQL Server each level
    is a statement of its own, stacked."""
    request = {"measures": ["revenue", "orders"], "by": ["country", "channel", "status"], "subtotals": "cube", "totals": True, "as_of": AS_OF}
    for name, d in DIALECTS.items():
        sql = Engine.from_file(MODEL, dialect=name).compile(request).sql
        assert ("GROUPING SETS" in sql.upper()) == d.one_scan, name


@pytest.mark.parametrize("body, message", [
    ({"subtotals": "cube", "by": ["month"]}, "one dimension"),
    ({"subtotals": "cube", "by": ["country", "channel", "status", "month", "acq_channel", "day"]}, "62 levels.*at most 30"),
    ({"subtotals": [[]], "by": ["country", "channel"]}, "totals row"),
    ({"subtotals": [["channel", "country"]], "by": ["country", "channel"]}, "rows of the breakdown themselves"),
    ({"subtotals": [["channel"], ["channel"]], "by": ["country", "channel"]}, "listed twice"),
    ({"subtotals": [["status"]], "by": ["country", "channel"]}, "not a dimension of `by`"),
    ({"subtotals": [["channel"], "country"], "by": ["country", "channel"]}, "expected true, false"),
    ({"subtotals": "cube", "by": ["country", "channel"], "sort": "revenue", "sort_groups": True}, "ask without sort_groups"),
    ({"subtotals": "cube", "by": ["country", "channel"], "formulas": {"is_total_country": "revenue"}, "measures": ["is_total_country"]}, "subtotal rows"),
    ({"subtotals": ["channel"], "by": ["country", "channel"]}, r'last dimension.*\[\["channel"\]\]'),
])
def test_bad_subsets_are_refused(engine, body, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["revenue"], **body})


def test_projected_totals_are_refused_with_a_cube(engine):
    with pytest.raises(QueryError, match="a cube"):
        engine.compile({"formulas": {"p": "projected(revenue)"}, "measures": ["p"], "by": ["cohort_month", "life_month"], "subtotals": "cube",
                        "as_of": AS_OF})
