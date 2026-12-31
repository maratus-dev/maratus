"""The statement is one SQL tree up to `finish` (docs/design/sql-tree.md): builder/sql.py's helpers write what is written by
hand here, and a statement drawn from the corpus is a sound tree whose only text is the model's."""
from __future__ import annotations

import copy
import datetime as dt
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlglot
from sqlglot import exp

from maratus import ModelError, QueryError, build, compiler, load
from maratus import sqltree as t
from maratus.builder import sql
from maratus.dialect import dialect
from maratus.model import Calendar, Model, Retail

sys.path.insert(0, str(Path(__file__).parent))
import compile_diff

DIALECTS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]
RETAIL = Calendar(fiscal_start=4, retail=Retail())


def same(tree: Any, text: str) -> None:
    got, want = t.tree_of(tree), sqlglot.parse_one(text, read="duckdb")
    assert got == want, (got.sql("duckdb"), text)


@pytest.mark.parametrize("name", DIALECTS)
def test_the_aggregates_are_their_text(name: str) -> None:
    d = dialect(name)
    largest = {"clickhouse": "coalesce(maxIfOrNull(q.v, q.v <> q.v), max(q.v))", "trino": "coalesce(max(q.v) FILTER (WHERE q.v <> q.v), max(q.v))"}
    texts = {"sum": "sum(q.v)", "count": "count(q.v)", "count_distinct": "count(DISTINCT q.v)", "min": "min(q.v)", "max": largest.get(name, "max(q.v)"),
             "avg": "avg(q.v)", "median": "quantile_cont(CAST(q.v AS DOUBLE), 0.5)", "quantile(0.9)": "quantile_cont(CAST(q.v AS DOUBLE), 0.9)",
             "stddev": "CASE WHEN count(q.v) > 1 THEN stddev_samp(q.v) END"}
    for agg, text in texts.items():
        same(sql.agg_t(agg, "q.v", d), text)
        same(sql.agg_t(agg, "q.v", d, ("counts",)), "approx_count_distinct(q.v)" if agg == "count_distinct" and d.approximates else text)


def test_the_helpers_are_their_text() -> None:
    same(sql.most_t("greatest", ["a"]), "a")
    same(sql.most_t("least", ["a", "b + 1", "c"]), "least(a, b + 1, c)")
    same(sql.dim_col_t("country"), '"__d_country"')
    ten = " UNION ALL ".join(f"SELECT {k} AS n" for k in range(10))
    same(sql.count_to_t(1), f"SELECT 1 * a.n AS n FROM ({ten}) AS a")
    same(sql.count_to_t(2), f"SELECT 1 * a.n + 10 * b.n AS n FROM ({ten}) AS a CROSS JOIN ({ten}) AS b")
    d, start = dialect("duckdb"), dt.date(2025, 12, 29)
    same(sql.spine_days_t(d, 2, [start, start + dt.timedelta(days=7)]), "SELECT DATE '2025-12-29' AS k2 UNION ALL SELECT DATE '2026-01-05' AS k2")
    same(sql.spine_together_t(d, [(0, "month"), (1, "week")], (start, start + dt.timedelta(days=8)), RETAIL),
         "SELECT DATE '2025-12-01' AS k0, DATE '2025-12-29' AS k1 UNION ALL SELECT DATE '2026-01-01' AS k0, DATE '2025-12-29' AS k1 "
         "UNION ALL SELECT DATE '2026-01-01' AS k0, DATE '2026-01-05' AS k1")


def _corpus() -> tuple[dict[str, Model], list[tuple[str, str, dict[str, Any]]]]:
    models, items = compile_diff.corpus(45, 7, controls=False)
    shop = load(Path(__file__).parents[1] / "examples" / "shop" / "model.yaml")
    items += [(f"shop:{n}", "shop", c.request) for n, c in [*shop.controls.items(), *shop.saved.items()]]
    built = {k: build(copy.deepcopy(v)) for k, (kind, v) in models.items() if kind == "raw"}
    return {**built, "shop": shop}, items


def _statements() -> Iterator[tuple[str, Model, exp.Expr]]:
    """The statements (and their probes) of the corpus as finish gets them, for every dialect."""
    models, items = _corpus()
    for origin, mk, req in items:
        for d in DIALECTS:
            try:
                drafted = compiler._draft(models[mk], copy.deepcopy(req), None, d, None)
            except (QueryError, ModelError):
                continue
            for x in (drafted.statement, drafted.probe):
                if x is not None:
                    yield f"{origin}|{d}", models[mk], x


def _words(model: Model) -> set[str]:
    """The words of the SQL the model writes, in lower case: its expressions, conditions, keys and tables."""
    return set(re.findall(r"\w+", repr(model).lower()))


def _made_of(model: Model) -> bool:
    """Whether the model writes literals into the tables made of others (a session's separator, a union's part, a condition)."""
    return bool(model.unions or model.queries or model.groups or any(f.sessions or f.changes for f in model.facts.values()))


# what stands in the model's text beside its own words: the engine's columns, aliases, literals and types put in its holes, the
# bounds of a dimension's tiers and bins, and the subquery of a table read as its changes (model/derived.py writes the three)
ENGINE = re.compile(
    r"__\w+|k?\d+e?|AS|IS|NOT|NULL|OR|AND|SELECT|FROM|WHERE|CAST|DATE|TIMESTAMP\w*|INTERVAL|day|month|DOUBLE|BIGINT|TEXT|Infinity|floor|coalesce"
    r"|row_number|OVER|PARTITION|ORDER|ROWS|PRECEDING|DESC",
    re.IGNORECASE,
)


def test_a_statement_is_a_sound_tree_whose_text_is_the_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every node stands in one place, under the parent it names (`finish` changes nodes in place, through their parent), and
    a Text leaf holds words of the model only: nothing of a request, nor a piece of the engine's own SQL."""
    monkeypatch.setattr(t, "print_ctes", lambda ctes: None)      # CTEs an answer and its probe share are printed once: leaves of whole SQL
    n = 0
    for origin, model, tree in _statements():
        n += 1
        assert tree.parent is None, origin
        ids: set[int] = set()
        for node in tree.walk():
            assert id(node) not in ids, (origin, node.sql())
            ids.add(id(node))
            assert all(c.parent is node for c in node.iter_expressions()), (origin, node.sql())
        known = _words(model)
        for leaf in tree.find_all(t.Text):
            if leaf.this.startswith("SELECT __b.") or isinstance(leaf, t.Relation) and leaf.this.startswith("("):       # a table the engine makes of others (groups, sessions, a union, changes): the model's words and
                assert not re.search(r"'(?!\d{4}-\d\d-\d\d')", leaf.this.replace("''", "")) or _made_of(model), (origin, leaf.this)      # ... the engine's; of a request at most as_of's date
                continue
            strange = [w for w in re.findall(r"\w+", leaf.this) if w.lower() not in known and not ENGINE.fullmatch(w)]
            assert not strange, (origin, leaf.this, strange)
    assert n > 250
