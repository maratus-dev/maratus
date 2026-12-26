"""The typed layer of SQL trees (sqltree.py): each function builds the tree sqlglot's parser makes of the same DuckDB text,
so a statement built as a tree is written for every database as its text would be; text pieces mix in."""
from __future__ import annotations

import datetime as dt

import pytest
import sqlglot

from maratus import sqltree as t
from maratus.dialect import dialect

DIALECTS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]


def same(tree, text: str) -> None:
    """The tree is the parse of the text: printed alike in every sqlglot dialect the engine writes."""
    want = sqlglot.parse_one(text, read="duckdb")
    tree = t.tree_of(tree.copy())                       # its text pieces (a table's name here) parsed
    for d in ("duckdb", "postgres", "clickhouse", "tsql", "trino", "oracle"):
        assert tree.sql(d) == want.sql(d), (d, tree.sql(d), want.sql(d))


def test_each_function_builds_what_the_parser_reads():
    same(t.select([t.alias(t.col("a b", "s"), "a b"), t.star("u")], t.subquery("SELECT 1 AS x", "s"),
                  where=t.or_(t.col("is_total", "s"), t.compare(t.col("__n", "s", quoted=False), "<=", t.lit(5))),
                  order_by=[t.ordered(t.col("x")), t.ordered(t.col("y"), desc=True), t.ordered(t.col("z"), desc=False, nulls_last=False)]),
         'SELECT s."a b" AS "a b", u.* FROM (SELECT 1 AS x) s WHERE s."is_total" OR s.__n <= 5 ORDER BY "x", "y" DESC NULLS LAST, "z" ASC NULLS FIRST')
    same(t.select([t.alias(t.window(t.func("sum", t.case([(t.not_(t.col("f")), t.lit(1))], t.lit(0))), order=[t.ordered(t.col("a"))], frame="running"), "n", quoted=False),
                   t.alias(t.window(t.func("max", t.case([(t.paren(t.and_(t.col("a"), t.not_(t.lit(False)))), t.col("v"))])), partition=[t.col("p"), t.col("q")]), "g", quoted=False),
                   t.alias(t.case([(t.not_(t.is_null(t.col("c", "r"))), t.window(t.func("rank"), order=[t.ordered(t.col("c", "r"), desc=True)]))]), "c"),
                   t.func("coalesce", t.col("f0", quoted=False), t.plus(t.col("n", quoted=False), t.lit(1))), t.cast("x", "DOUBLE")], "t"),
         'SELECT sum(CASE WHEN NOT "f" THEN 1 ELSE 0 END) OVER (ORDER BY "a" ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS n, '
         'max(CASE WHEN ("a" AND NOT FALSE) THEN "v" END) OVER (PARTITION BY "p", "q") AS g, '
         'CASE WHEN r."c" IS NOT NULL THEN rank() OVER (ORDER BY r."c" DESC NULLS LAST) END AS "c", coalesce(f0, n + 1), CAST(x AS DOUBLE) FROM t')
    same(t.union_all(["SELECT 1", "SELECT 2", t.select([t.lit(3)])]), "SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3")


def test_in_query_and_mod_build_what_the_parser_reads():
    same(t.select([t.star()], t.table("t"), where=t.in_query(t.col("a", "t", quoted=False), t.select([t.col("__k", quoted=False)], t.table("s", "__s")))),
         "SELECT * FROM t WHERE t.a IN (SELECT __k FROM s AS __s)")
    same(t.select([t.mod(t.col("a", "t", quoted=False), t.lit(7))], t.table("t")), "SELECT t.a % 7 FROM t")


def test_the_layer_of_the_builder_mixins():
    """The shapes added for cohorts, funnels, lookups and windows, each the parse of its text."""
    same(t.select([t.col("k")], t.table("g"), group_by=[t.col("k")], having=t.compare(t.agg("count"), ">", t.lit(1))),
         'SELECT "k" FROM g GROUP BY "k" HAVING COUNT(*) > 1')
    same(t.between(t.col("d"), t.lit(1), t.lit(5)), '"d" BETWEEN 1 AND 5')
    same(t.select([t.star()], t.subquery(t.union(["SELECT 1", "SELECT 2", t.select([t.lit(3)])]), "u")), "SELECT * FROM (SELECT 1 UNION SELECT 2 UNION SELECT 3) u")
    same(t.select([t.scalar(t.select([t.lit(1)]))]), "SELECT (SELECT 1)")
    same(t.select([t.star()], t.table("g"), where=t.in_query(t.col("k"), t.select([t.col("k")], t.table("h")))),
         'SELECT * FROM g WHERE "k" IN (SELECT "k" FROM h)')
    same(t.select([t.interval_expr(t.times(t.col("n", "x", quoted=False), t.lit(3)), "MONTH")]), "SELECT INTERVAL (x.n * 3) MONTH")
    same(t.select([t.case_of(t.col("k"), [(t.lit(1), t.lit("a")), (t.lit(2), t.lit("b"))], t.lit("c"))]),
         'SELECT CASE "k" WHEN 1 THEN \'a\' WHEN 2 THEN \'b\' ELSE \'c\' END')
    for frame, text in ((t.REST, "CURRENT ROW AND UNBOUNDED FOLLOWING"), (t.RUNNING, "UNBOUNDED PRECEDING AND CURRENT ROW")):
        same(t.select([t.alias(t.framed(t.agg("min", t.col("v")), [t.col("k")], [t.ordered(t.col("t"))], frame, "RANGE"), "m")]),
             f'SELECT min("v") OVER (PARTITION BY "k" ORDER BY "t" RANGE BETWEEN {text}) AS "m"')


def test_a_value_of_a_request_is_a_literal_not_text():
    """A value reaches SQL as a literal node, escaped by the generator: a quote in it cannot end the literal."""
    hostile = "x' OR 1=1 --"
    tree = t.select([t.star()], sqlglot.exp.to_table("t"), where=t.compare(t.col("country"), "=", t.lit(hostile)))
    assert tree.sql("duckdb") == """SELECT * FROM t WHERE "country" = 'x'' OR 1=1 --'"""
    assert sqlglot.parse_one(tree.sql("duckdb")).find(sqlglot.exp.Literal).this == hostile
    assert [t.lit(v).sql("duckdb") for v in (None, True, 2, 2.5, dt.date(2026, 1, 2))] == ["NULL", "TRUE", "2", "2.5", "CAST('2026-01-02' AS DATE)"]


def test_text_pieces_mix_in():
    """A piece still written as text is printed as it is for DuckDB, parsed once in place for the others."""
    rows = 'SELECT "a", "b" FROM t WHERE "a" > 1'
    tree = t.select([t.star()], t.subquery(rows, "u"), where=t.paren("u.a IS NULL OR u.b = 2"), order_by=[t.ordered(t.col("a"))])
    text = f'SELECT * FROM ({rows}) AS u WHERE (u.a IS NULL OR u.b = 2) ORDER BY "a"'
    assert t.duckdb_text(tree) == text
    assert t.texts(tree) == f"{rows}\nu.a IS NULL OR u.b = 2"
    same(t.tree_of(tree.copy()), text)
    assert not list(t.tree_of(tree.copy()).find_all(t.Text))


@pytest.mark.parametrize("name", DIALECTS)
def test_finish_writes_a_tree_as_it_writes_its_text(name):
    d = dialect(name)
    rows = "SELECT CAST(date_trunc('month', d) AS DATE) AS m, round(sum(x) / count(*), 2) AS v FROM t GROUP BY 1"
    tree = t.select([t.star()], t.subquery(rows, "u"), where=t.compare(t.col("v"), ">", t.lit(1.5)), order_by=[t.ordered(t.col("m"), desc=False)])
    text = f'SELECT * FROM ({rows}) AS u WHERE "v" > 1.5 ORDER BY "m" ASC'
    assert d.finish(tree) == d.finish(text)


def test_two_texts_are_one_piece_only_when_they_are_the_same():
    """Equal pieces are written once (a condition, a key of a dict): `'de'` is not `'DE'`, though sqlglot compares a node's
    text without its letter case."""
    assert t.piece("country = 'de'") != t.piece("country = 'DE'") and t.piece("country = 'de'") == t.piece("country = 'de'")
    assert t.and_(t.piece("country = 'de'"), t.lit(True)) != t.and_(t.piece("country = 'DE'"), t.lit(True))
    assert len(dict.fromkeys([t.piece("a = 'x'"), t.piece("a = 'X'"), t.piece("a = 'x'")])) == 2


def test_recursive_reads_text_and_trees():
    assert t.recursive(t.select([t.star()], t.subquery("WITH RECURSIVE r AS (SELECT 1) SELECT * FROM r", "u")))
    assert not t.recursive(t.select([t.star()], t.subquery("WITH r AS (SELECT 1) SELECT * FROM r", "u")))


@pytest.mark.parametrize("tree", [
    lambda: t.times(t.col("a"), t.div(t.col("b"), t.col("c"))),
    lambda: t.times(t.col("a"), t.times(t.div(t.col("b"), t.col("c")), t.col("e"))),
    lambda: t.or_(t.col("a"), t.or_(t.col("b"), t.col("c"), t.col("e")), t.col("f")),
    lambda: t.and_(t.col("a"), t.and_(t.col("b"), t.and_(t.col("c"), t.col("e")))),
])
def test_an_operand_without_parentheses_stands_where_the_parser_reads_it(tree):
    """a * (b / c) is written a * b / c: a rule that puts a cast on a division's left side, or computes a repeated
    condition once, finds in the tree what it would find in the text."""
    text = t.duckdb_text(tree())
    assert tree() == sqlglot.parse_one(text, read="duckdb"), text
    assert "(" not in text


def test_a_name_without_quotes_gets_none():
    """`At` is a reserved word to DuckDB, not one it refuses as a column: quoted in the text parsed for PostgreSQL, it
    would be read in its case there (`"At"` is not `at`)."""
    assert t.duckdb_text(t.select([t.col("At", "l", quoted=False)], t.table("labels", "l"))) == "SELECT l.At FROM labels AS l"


def test_a_condition_is_whole_after_it_was_written_into_another():
    """x AND (y AND z) is written flat: the parts are copied, so the caller's condition can be written a second time (22 Dec
    2026: a filter of two parts of a date, read by two scans of a funnel, was empty in the second)."""
    both = t.and_(t.compare(t.col("a"), "=", t.lit(1)), t.compare(t.col("b"), "=", t.lit(2)))
    c = t.not_(t.is_null(t.col("c")))
    once, twice = t.and_(c.copy(), both), t.and_(c.copy(), both)
    assert once.sql("duckdb") == twice.sql("duckdb") == 'NOT "c" IS NULL AND "a" = 1 AND "b" = 2'


def test_a_factor_is_whole_after_it_was_multiplied():
    """a * (x / y) is written (a * x) / y: the quotient is copied first, or the second product would hold the first one's a."""
    share = t.div(t.col("x"), t.col("y"))
    assert [t.times(t.col(a), share).sql("duckdb") for a in "ab"] == ['"a" * "x" / "y"', '"b" * "x" / "y"']
