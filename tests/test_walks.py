"""walks.py's walks do what sqlglot's walk() and transform() do, and a rule's mark says every kind of node it changes."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import cast

import pytest
import sqlglot
from sqlglot import exp

from maratus import walks
from maratus.dialect import dialect
from maratus.walks import bottom_up, find, nodes, on, rewritten

sys.path.insert(0, str(Path(__file__).parent))
from test_builder_trees import _statements

SQL = """WITH a AS (SELECT sum(x + 1) AS s, k FROM t GROUP BY k), b AS (SELECT round(round(s, 2) + 1, 1) AS r FROM a WHERE s > 1 AND k IN (1, 2, 3))
SELECT CASE WHEN r > 2 THEN r ELSE -r END AS v, round(r) FROM b JOIN a ON a.k = b.r ORDER BY v LIMIT 3"""


@on(exp.Round, exp.Add)
def _marked(node: exp.Expr) -> exp.Expr:
    """round(x, n) as f(x) (a new node over the same argument), x + 1 changed in place."""
    if isinstance(node, exp.Round):
        return exp.func("f", node.this)
    if isinstance(node, exp.Add):
        node.set("expression", exp.Literal.number(9))
    return node


def _old_bottom_up(tree: exp.Expr) -> exp.Expr:
    for node in reversed(list(tree.walk())):
        new = _marked(node)
        if new is not node:
            if node is tree:
                tree = new
            else:
                node.replace(new)
    return tree


@pytest.mark.parametrize("text", [SQL, "SELECT 1", "round(round(a, 1) + 1, 2)"])      # the root itself replaced, last
def test_the_walks_are_sqlglots(text: str) -> None:
    tree = sqlglot.parse_one(text, read="duckdb")
    assert [id(n) for n in nodes(tree)] == [id(n) for n in tree.walk()]
    assert [id(n) for n in find(tree, exp.Func, exp.Select)] == [id(n) for n in tree.find_all(exp.Func, exp.Select)]
    out = rewritten(tree.copy(), _marked)
    assert out.sql() == tree.copy().transform(_marked, copy=False).sql() != tree.sql() or text == "SELECT 1"
    up = bottom_up(tree.copy(), [_marked, _marked])
    assert up.sql() == _old_bottom_up(tree.copy()).sql()
    if text != "SELECT 1":        # inside a node it replaced: bottom_up goes, transform does not
        assert "ROUND" not in up.sql() and "ROUND" in out.sql()
    for x in (out, up):
        assert all(c.parent is n for n in x.walk() for c in n.iter_expressions())


# what the rules look for: dates and their parts, windows, quantiles, ordinals, orders, a series' days, names no database agrees on
ZOO = """WITH __n AS MATERIALIZED (SELECT 1 AS n), p AS MATERIALIZED (SELECT 1 AS k, 2 AS c0), g AS (SELECT DISTINCT k FROM p ORDER BY k)
SELECT hour(d), minute(d), second(d), quarter(d), week(d), dayofyear(d), isodow(d), dayofweek(d), dayname(d), monthname(d), epoch(d),
    strftime(d, '%A %u'), date_trunc('month', d), date_diff('day', a, b), date_diff('second', a, b), CAST(d + 3 AS DATE), CAST(d AS DATE) - 3,
    d + INTERVAL 3 DAY, d - INTERVAL (n) MONTH, CAST(d AS DATE) = d + 1, coalesce(CAST(d AS DATE), d + 1), starts_with(s, 'x'),
    __moment(d + 30), __datediff_big_second(a, b), __window_funnel(7, d, x), CAST('-Infinity' AS DOUBLE), CAST(NULL AS DOUBLE) + 1,
    avg(x), power(x, 2), sum(x), x / y, nullif(x, 0), least(a, b), greatest(a, NULL), a = b AS same, CAST(a > b AS INTEGER), TRUE AS t,
    round(x, 2), quantile_cont(x, 0.5), approx_count_distinct(x), sum(x * (SELECT max(r) FROM g)), row_number() OVER () AS rn,
    lag(x) OVER (ORDER BY d) AS before, CASE WHEN k IN (SELECT k FROM g) THEN 1 END AS among, "order", key
FROM p LEFT JOIN g ON p.k = g.k OR g.k IS NULL CROSS JOIN LATERAL (SELECT 1 AS one) AS w CROSS JOIN (SELECT DISTINCT k FROM g) AS v
WHERE p.flag AND a = b GROUP BY 1, p.k HAVING count(*) > 1 ORDER BY 1, d LIMIT 5"""

TOP = "WITH a AS (SELECT 1 AS k) SELECT k FROM a ORDER BY k LIMIT 3"
KEYS = "SELECT r.v FROM r CROSS JOIN (SELECT DISTINCT g.k1 AS k1 FROM g) AS w"
NAMED = "SELECT max(q) AS q, sum(s - q) AS d, CAST(w AS DECIMAL(10, 2)), least(n, w / 2) FROM k WHERE u < DATE '2026-03-31' AND u >= CAST(w AS DATE)"      # an alias named as a column beside it; a time beside days; a decimal; a number beside a double
BELOW = "SELECT -0.25 AS v FROM p WHERE k IN (1, 2)"
SAMPLE = "SELECT count(*) FROM p AS r TABLESAMPLE (9 ROWS)"
OLDER = """SELECT r.k0 AS k0, concat('u', r.k0) AS u, r.k0 IN (1, r.k1) AS i, count(*) AS c FROM (SELECT x.a AS k0, x.b AS k1, sum(1) OVER (ORDER BY x.a) AS __p
FROM x JOIN (SELECT 1 * a.n + 10 * b.n AS n FROM d AS a CROSS JOIN d AS b) AS n ON x.__probe_j = n.__probe_j) AS r GROUP BY GROUPING SETS ((r.k0, r.k1), ())"""     # what ClickHouse's older versions need
UNSEEN = {"_cases_joined", "_edges_as_windows", "_marks_joined", "_sample_joined"}      # joins of whole statements: the test below


def test_a_rule_leaves_a_node_of_another_kind_as_it_is() -> None:
    """A mark that is too narrow would leave SQL a database refuses, and say nothing."""
    dialects = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]
    days = "SELECT b.k, n.n FROM __n n CROSS JOIN (SELECT k, e FROM p) AS b WHERE n.n <= b.e"
    zoo = [sqlglot.parse_one(x, read="duckdb") for x in (ZOO, days, "SELECT s.n FROM __oracle_sequence(3) AS s(n)", "SELECT 1 AS x FROM p LEFT JOIN n ON p.__probe_j = n.__probe_j",
                                                     "SELECT t.*, f.v AS v, t.a // t.b AS w FROM t LEFT JOIN (SELECT o.k AS k, count(*) AS v FROM o GROUP BY o.k) AS f ON f.k = t.k", "SELECT 1 AS n UNION ALL SELECT CAST(NULL AS DOUBLE) AS n",
                                                     "SELECT (SELECT x FROM k WHERE 1 = 0) AS e, __wall(d) AS w, coalesce(ts, CAST(d AS TIMESTAMP)) AS c FROM k WHERE ts > TIMESTAMP '2026-03-01 09:00:00'", TOP, KEYS, NAMED, BELOW, SAMPLE, OLDER)]
    for d in dialects:
        dialect(d)                      # every dialect's rules are marked when its module is read
    changed = set()
    assert len(walks._KINDS) > 40
    for rule, kinds in list(walks._KINDS.items()):
        for tree in zoo:
            tree = tree.copy()
            text = repr(tree)
            for node in [n for n in nodes(tree) if not isinstance(n, kinds)]:
                assert rule(node) is node, (rule.__name__, node.sql("duckdb"))
            assert repr(tree) == text, rule.__name__
            for node in nodes(tree):
                if isinstance(node, kinds) and rule(node) is not node:
                    changed.add(rule.__name__)
            if repr(tree) != text:
                changed.add(rule.__name__)
    unseen = {r.__name__ for r in walks._KINDS} - changed - {"go"}
    assert unseen <= UNSEEN, f"nothing in ZOO for {sorted(unseen - UNSEEN)}"


def test_a_rules_mark_holds_every_kind_it_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The statements of the corpus in each database's SQL are the same when every rule is called on every node."""
    drafted = [(origin, x) for n, (origin, _, x) in enumerate(_statements()) if n % 5 == 0]
    assert len(drafted) > 50
    marked = [dialect(origin.rsplit("|", 1)[1]).finish(x.copy()) for origin, x in drafted]
    monkeypatch.setattr(walks, "kinds_of", lambda rule: (cast(type[exp.Expr], exp.Expr),))
    for (origin, x), text in zip(drafted, marked):
        assert dialect(origin.rsplit("|", 1)[1]).finish(x.copy()) == text, origin
