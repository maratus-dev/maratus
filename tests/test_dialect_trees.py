"""The pieces of SQL a dialect writes as trees (dialect_trees.py): each is the tree sqlglot's parser makes of its DuckDB
text, for every dialect and calendar, and a period of a calendar is the one dates.py computes."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from maratus import sqltree as t
from maratus.dates import _move, _next_start, _start
from maratus.dialect import DuckDB, _deep, dialect
from maratus.dialect_trees import holes, shaped, shaped_join
from maratus.model import Calendar, Retail

DIALECTS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]
CALENDARS = {
    "plain": Calendar(),
    "sunday, fiscal April": Calendar(week_start=6, fiscal_start=4),
    "retail nearest January": Calendar(retail=Retail()),
    "retail last March, 5-4-4, Monday": Calendar(fiscal_start=2, retail=Retail(weeks=(5, 4, 4), year_end=3, week_start=0, year_ends="last")),
    "retail last December": Calendar(retail=Retail(year_end=12, week_start=3, year_ends="last")),
}
GRAINS = ["day", "week", "month", "quarter", "year"]
FISCAL = ["fiscal_quarter", "fiscal_year"]
RETAIL = ["retail_week", "retail_month", "retail_quarter", "retail_year"]
X = "q.__a"                 # pieces of the model's text: a column, an expression
Y = "date_diff('day', q.__a, __anchor) + 1"
MOMENT = dt.datetime(2026, 3, 29, 1, 30, 5, 120, tzinfo=dt.UTC)


def written(d: DuckDB) -> list[tuple[str, exp.Expr, str | dict[str, str]]]:
    """(what, the piece, its DuckDB text written by hand: one for every dialect, or by dialect with "" for the others)."""
    c = '"__d_country"'
    product = "exp(sum(ln(v)) OVER (PARTITION BY g))"
    minus_day = "CAST(q.__a - INTERVAL '1 day' AS DATE)"
    midnight = "CAST(q.__a AS TIMESTAMP) + INTERVAL '600 minute'"
    values = ", ".join(str(n) for n in range(1001))
    maximum = {"": "max(v)", "clickhouse": "coalesce(maxIfOrNull(v, v <> v), max(v))", "trino": "coalesce(max(v) FILTER (WHERE v <> v), max(v))"}
    same = "coalesce(CAST(a.k0 AS TEXT), '') = coalesce(CAST(b.k0 AS TEXT), '') AND (a.k0 IS NULL) = (b.k0 IS NULL)"
    nothing = {"": "CAST(NULL AS {})", "clickhouse": "NULL"}
    return [
        ("date", d.date_t(dt.date(2026, 2, 28)), "DATE '2026-02-28'"),
        ("as_date", d.as_date_t(Y), f"CAST({Y} AS DATE)"),
        ("instant", d.instant_t(MOMENT), "TIMESTAMPTZ '2026-03-29 01:30:05+00'"),
        ("wall_clock", d.wall_clock_t(MOMENT), {"": "TIMESTAMP '2026-03-29 01:30:05.000120'", "clickhouse": "CAST('2026-03-29 01:30:05' AS TIMESTAMP)"}),
        ("plus", d.plus_t(X, Y), {"": f"CAST({X} + CAST({Y} AS INTEGER) AS DATE)", "pg_duckdb": f"CAST({X} + CAST(CAST({Y} AS BIGINT) AS INTEGER) AS DATE)"}),
        ("days", d.days_t(X, "__anchor"), "date_diff('day', __anchor, q.__a)"),
        ("seconds", d.seconds_t(X, "__anchor"), {
            "": "date_diff('second', CAST(__anchor AS TIMESTAMP), CAST(q.__a AS TIMESTAMP))",
            "clickhouse": "date_diff('second', __wall(__anchor), __wall(q.__a))",
            "mssql": "__datediff_big_second(CAST(__anchor AS TIMESTAMP), CAST(q.__a AS TIMESTAMP))"}),
        ("utc_clock", d.utc_clock_t(X, "Europe/Berlin"), "CAST(timezone('UTC', timezone('Europe/Berlin', CAST(q.__a AS TIMESTAMP))) AS TIMESTAMP)"),
        ("utc_clock UTC", d.utc_clock_t(X, "UTC"), X),
        ("minutes_before", d.minutes_before_t(X, 90), {"": "(q.__a) - INTERVAL '90 minute'", "mssql": "CAST(q.__a AS TIMESTAMP) - INTERVAL '90 minute'"}),
        ("moment", d.moment_t("started_on + 30"), {"": "started_on + 30", "mssql": "__moment(started_on + 30)"}),
        ("day_before", d.day_before_t(X), {"": "q.__a - 1", "mssql": minus_day, "trino": "CAST(q.__a + INTERVAL '-1 day' AS DATE)"}),
        ("at_minutes", d.at_minutes_t(X, 600), {"": "q.__a + INTERVAL '600 minute'", "mssql": midnight, "trino": midnight}),
        ("same", d.same_t("a.k0", "b.k0"), {"": "a.k0 IS NOT DISTINCT FROM b.k0", "postgres": same}),
        ("same keyed", d.same_t("a.k0", "b.k0", keyed=True), "a.k0 IS NOT DISTINCT FROM b.k0"),
        ("one_of", d.one_of_t(c, [t.lit("DE"), t.lit("it's")]), f"{c} IN ('DE', 'it''s')"),
        ("one_of 1001", d.one_of_t("x", [t.lit(n) for n in range(1001)]), {
            "": f"x IN ({values})", "oracle": f"(x IN ({values.removesuffix(', 1000')}) OR x IN (1000))"}),
        ("empty", d.empty_t(), {"": "CAST(NULL AS DOUBLE)", "clickhouse": "materialize(CAST(NULL AS UTINYINT))"}),
        *[(f"null_of {ty}", d.null_of_t(ty), {k: v.format(ty) for k, v in nothing.items()}) for ty in ("DOUBLE", "BIGINT")],
        *[(f"null_of {ty}", d.null_of_t(ty), f"CAST(NULL AS {ty})") for ty in ("INTEGER", "DATE", "VARCHAR")],
        ("quantile", d.quantile_t("v", 0.9), "quantile_cont(CAST(v AS DOUBLE), 0.9)"),
        ("hash8", d.hash8_t("__entity"), "substr(md5(CAST(__entity AS VARCHAR)), 1, 8)"),
        ("maximum", d.maximum_t("v"), maximum),
        ("count_distinct", d.count_distinct_t("v"), "count(DISTINCT v)"),
        ("count_distinct approximate", d.count_distinct_t("v", True), {
            "": "approx_count_distinct(v)", **({} if d.approximates else {d.name: "count(DISTINCT v)"})}),
        ("item", d.item_t("st", 2), "st[3]"),
        ("steady", d.steady_t("sum(v)"), {"": "__steady(sum(v))", "duckdb": "round(sum(v), 6)"}),
        ("product_over", d.product_over_t("v", lambda fn: t.window(fn, [t.col("g", quoted=False)])), {
            "": product, "duckdb": "product(v) OVER (PARTITION BY g)",
            "clickhouse": "arrayProduct(arrayPushBack(groupArray(v) OVER (PARTITION BY g), 1.0))"}),
        *([("funnel_level", d.funnel_level_t(3600, "r.__t", ["r.__s1", "r.__s2"]),
            "__window_funnel(3600000000, toUInt64(toUnixTimestamp64Micro(__wall(r.__t))), r.__s1, r.__s2)")] if d.window_funnel else []),
    ]


def calendar_pieces(d: DuckDB, x: str = X) -> list[tuple[str, exp.Expr, Callable[[dt.date], dt.date]]]:
    """(what, the piece over the day x, the day it is by dates.py) of every period and every shift of the dialect's calendar."""
    cal = d.cal
    out: list[tuple[str, exp.Expr, Callable[[dt.date], dt.date]]] = []
    for n in (-1, 0, 2):
        for u in [*GRAINS, *(FISCAL if cal.fiscal_start else ()), *(["retail_week", "retail_year"] if cal.retail else ())]:
            out.append((f"shift {n} {u}", d.shift_t(x, n, u), lambda day, n=n, u=u: _move(day, n, u, cal)))
    for g in [*GRAINS, *(FISCAL if cal.fiscal_start else ()), *(RETAIL if cal.retail else ())]:
        out.append((f"trunc {g}", d.trunc_t(g, x), lambda day, g=g: _start(g, day, cal)))
        out.append((f"period_last {g}", d.period_last_t(d.trunc_t(g, x), g), lambda day, g=g: _next_start(day, g, cal) - dt.timedelta(days=1)))
    return out


def tree_is_text(tree: exp.Expr, text: str) -> None:
    """The tree (its text pieces parsed in place) is the parse of the text, and is printed alike in every database's SQL."""
    got, want = t.tree_of(tree), sqlglot.parse_one(text, read="duckdb")
    assert got == want, (got.sql("duckdb"), text)
    for w in ("duckdb", "postgres", "clickhouse", "tsql", "trino", "oracle"):
        assert got.sql(w) == want.sql(w), w


@pytest.mark.parametrize("name", DIALECTS)
def test_each_expression_is_the_parse_of_its_text(name: str) -> None:
    for what, tree, texts in written(dialect(name)):
        text = texts if isinstance(texts, str) else texts.get(name, texts[""])
        try:
            tree_is_text(tree, text)
        except AssertionError as e:
            raise AssertionError(f"{name}: {what}: {e}") from e


@pytest.mark.parametrize("cal", list(CALENDARS))
@pytest.mark.parametrize("name", DIALECTS)
def test_a_period_of_each_calendar_is_a_tree_as_the_parser_makes_it(name: str, cal: str) -> None:
    """The passes of the other databases look for the nodes sqlglot's parser makes: the tree is what its own text parses to."""
    for what, tree, _ in calendar_pieces(dialect(name).with_calendar(CALENDARS[cal])):
        tree = t.tree_of(tree)
        with _deep():                 # as the engine reads it: a retail month nests past Python's 1000 frames (Python 3.11 under pytest, 26 Dec 2026)
            assert tree == sqlglot.parse_one(tree.sql("duckdb"), read="duckdb"), (name, cal, what)


@pytest.mark.parametrize("cal", list(CALENDARS))
def test_the_periods_of_each_calendar_are_those_of_dates_py(cal: str) -> None:
    """Every period and shift in SQL, computed by DuckDB, is the day dates.py computes, over seven years of days (leap
    years, retail years of 52 and 53 weeks)."""
    pieces = calendar_pieces(DuckDB().with_calendar(CALENDARS[cal]), "x.d")
    days = t.relation("(SELECT CAST(range AS DATE) AS d FROM range(DATE '2019-12-20', DATE '2027-02-10', INTERVAL 1 DAY)) AS x")
    con = duckdb.connect()
    rows = con.execute(DuckDB().finish(t.select([t.col("d", "x", quoted=False), *(t.alias(p, f"c{i}") for i, (_, p, _) in enumerate(pieces))], days))).fetchall()
    assert len(rows) > 2500
    for day, *got in rows:
        for (what, _, by_dates), v in zip(pieces, got):
            assert v == by_dates(day), (cal, what, day)


@pytest.mark.parametrize("name", DIALECTS)
def test_a_tree_piece_written_twice_is_copied(name: str) -> None:
    """A piece a form writes in more than one place (same, a retail period, a maximum) stands in each as a node of its
    own: the tree stays a tree (a node with two parents would be printed once and moved by the passes)."""
    d = dialect(name).with_calendar(CALENDARS["retail nearest January"])
    x = t.col("k0", "a", quoted=False)
    for tree in (d.same_t(x, t.col("k0", "b", quoted=False)), d.trunc_t("retail_month", x.copy()), d.shift_t(x.copy(), 1, "retail_year"),
                 d.maximum_t(x.copy()), d.one_of_t(x.copy(), [t.lit(1), t.lit(2)])):
        ids = [id(n) for n in tree.walk()]
        assert len(ids) == len(set(ids))
        assert all(n.parent is p for p in tree.walk() for n in p.iter_expressions())


@pytest.mark.parametrize("name", DIALECTS)
def test_each_shape_is_its_text(name: str) -> None:
    """Subqueries and joins of the database's own functions: their text with holes, filled with trees."""
    d = dialect(name)
    hi = t.minus(t.col("__b", "q", quoted=False), t.col("__a", "q", quoted=False))
    tree_is_text(t.select([t.star()], t.subquery(d.sequence_t(hi), "s")), f"SELECT * FROM {d.sequence('q.__b - q.__a')} s")
    tree_is_text(d.values_upto_t([1, 7, 30], "k0", "(SELECT max(k0) FROM g)"), d.values_upto([1, 7, 30], "k0", "(SELECT max(k0) FROM g)"))
    numbers = d.numbers(3)
    assert (d.numbers_t(3) is None) == (numbers is None)
    if numbers is not None:
        tree_is_text(t.select([t.star()], t.subquery(d.numbers_t(3), "x")), f"SELECT * FROM {numbers} x")
    joined = t.select([t.star()], exp.to_table("q"))
    joined.append("joins", d.numbers_to_t(d.days_t("q.__b", "q.__a")))
    days = d.numbers_to("date_diff('day', q.__a, q.__b)")
    tree_is_text(joined, f"SELECT * FROM q {days}")
    tree_is_text(d.array_of_t("y", "t", 3), d.array_of("y", "t", 3))
    if d.folds:
        step = [t.plus(d.item_t("s", 0), "y"), t.times(d.item_t("s", 1), t.lit(2))]
        text = d.fold("i.ys", ["i.c0", "i.c1"], "s", "y", ["s[1] + y", "s[2] * 2"])
        # printed: the parser reads a lambda's own names as bare identifiers, the engine writes them as columns
        assert d.finish(d.fold_t("i.ys", ["i.c0", "i.c1"], "s", "y", step)) == d.finish(sqlglot.parse_one(text, read="duckdb"))


def test_a_shape_is_parsed_once_and_filled_anew():
    a, b = holes(2)
    one, two = shaped(f"coalesce({a}, {b}, {a})", t.col("x"), t.lit(0)), shaped(f"coalesce({a}, {b}, {a})", t.col("y"), t.lit(1))
    assert one.sql("duckdb") == 'COALESCE("x", 0, "x")' and two.sql("duckdb") == 'COALESCE("y", 1, "y")'
    join = shaped_join(f"JOIN __n n ON n.n <= {a}", t.lit(5))
    assert isinstance(join, exp.Join) and join.sql("duckdb") == "JOIN __n AS n ON n.n <= 5"


@pytest.mark.parametrize("name", DIALECTS)
def test_how_a_cte_is_kept(name: str) -> None:
    d = dialect(name)
    held = "" if name in ("clickhouse", "trino") else "MATERIALIZED "
    small = "MATERIALIZED " if name in ("postgres", "pg_duckdb", "mssql") else ""
    for kept, text in ((d.once_t, small), (d.held_once_t, held), (d.computed_once_t, held), (d.rows_once_t, "")):
        statement = t.select([t.star()], exp.to_table("c"))
        statement.set("with_", exp.With(expressions=[t.cte("c", "SELECT 1", materialized=kept)]))
        tree_is_text(statement, f"WITH c AS {text}(SELECT 1) SELECT * FROM c")
