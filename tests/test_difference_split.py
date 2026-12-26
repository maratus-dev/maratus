"""A difference's parts split inside the measure (docs/design/difference.md, "A difference inside a formula"): by the terms of
its formula, and in the totals row into mix and rate. Each step's measure and terms are the reference evaluator's
answers; the split is computed here from its definition, the Owen value, by going through every order of the
differences and, within each difference, every order of the terms, not by the engine's formula."""
from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from conftest import MODEL, said, shop_engine
from reference import Evaluator, with_roles

from maratus import Engine, QueryError
from maratus.difference import compile_difference, difference_rows
from maratus.model import load

AS_OF = "2026-04-01"
START = {"measures": ["aov"], "by": ["country"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF, "totals": True, "min_group": False}
END = {**START, "measures": ["aov@paid"], "period": ["2026-02-01", "2026-03-31"]}
# the four steps (bit 0: @paid, bit 1: the period), each with its terms as the reference evaluator answers them
STEPS = [{"measures": [f"revenue{m}", f"orders{m}"], "period": p} for p in (START["period"], END["period"]) for m in ("", "@paid")]


def answers(con) -> dict[tuple, list[tuple[float, float]]]:
    """Row key (country, is_total) -> each step's (revenue, orders)."""
    ev = Evaluator(with_roles(load(MODEL)), con)
    out: dict[tuple, list[tuple[float, float]]] = {}
    for on, s in enumerate(STEPS):
        for r in ev.answer({**{k: v for k, v in START.items() if k not in ("measures", "period")}, **s}):
            out.setdefault((r[0], bool(r[-1])), [(0.0, 0.0)] * 4)[on] = (float(r[1] or 0), float(r[2] or 0))
    return out


def owen(values: list[list[float]], k: int, f) -> list[list[float]]:
    """Each difference's part split by term: every order of the k differences, and within each difference every order
    of its terms; term j's value in a coalition is its value at the step of the differences applied to it."""
    n = len(values[0])
    parts = [[0.0] * n for _ in range(k)]
    count = 0
    for order in itertools.permutations(range(k)):
        for inner in itertools.product(*(list(itertools.permutations(range(n))) for _ in range(k))):
            applied = [0] * n
            before = f([values[applied[j]][j] for j in range(n)])
            for i in order:
                for j in inner[i]:
                    applied[j] |= 1 << i
                    after = f([values[applied[j]][j] for j in range(n)])
                    parts[i][j] += after - before
                    before = after
            count += 1
    return [[p / count for p in row] for row in parts]


def test_each_part_splits_by_revenue_and_orders(con, backend):
    """aov against aov@paid of February and March: each part, the share of the average order the paid filter and the
    period move, split into what revenue and what orders moved. Against the Owen value of the reference's numbers; not the
    split that takes the numerator first; the terms of a part add up to it."""
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, START, END, engine.tables, engine.dialect, split="formula")
    columns, rows, notes = difference_rows(b, backend.query(b.sql))
    assert columns == ("country", "step", "part", "through", "value", "is_total")
    assert [n.code for n in said(notes, backend)] == ["DIFFERENCE_PARTS", "DIFFERENCE_SPLIT"]
    for key, values in answers(con).items():
        got = [r for r in rows if (r[0], r[-1]) == key]
        assert [(r[1], r[3]) for r in got] == [(0, None), (1, "revenue"), (1, "orders"), (2, "revenue"), (2, "orders"), (3, None)]
        want = owen([list(v) for v in values], 2, lambda x: x[0] / x[1])
        assert [r[4] for r in got[1:5]] == pytest.approx([want[0][0], want[0][1], want[1][0], want[1][1]], rel=1e-9, abs=1e-9)
        assert got[0][4] == pytest.approx(values[0][0] / values[0][1]) and got[-1][4] == pytest.approx(values[3][0] / values[3][1])
        assert sum(r[4] for r in got[1:5]) == pytest.approx(got[-1][4] - got[0][4], rel=1e-9)
        (a, b0), (a1, b1) = values[0], values[1]
        first = [(a1 - a) / b0, a1 * (1 / b1 - 1 / b0)]          # the numerator taken first, for @paid alone from the start
        assert abs(first[0] - (a1 - a) * (1 / b0 + 1 / b1) / 2) > 0.5
    plain = compile_difference(engine.model, START, END, engine.tables, engine.dialect)
    _, unsplit, _ = difference_rows(plain, backend.query(plain.sql))
    for r in unsplit:
        if r[1] in (1, 2):
            pieces = [x[4] for x in rows if (x[0], x[1], x[-1]) == (r[0], r[1], r[-1])]
            assert sum(pieces) == pytest.approx(r[3], rel=1e-9, abs=1e-9)


def test_the_totals_row_splits_into_mix_and_rate(con, backend):
    """The same difference with split mix: the countries' rows are their own differences, unsplit; the totals row's parts split
    into mix (the countries' shares of the orders moved) and rate (each country's average order moved), each change
    between two steps by Kitagawa, averaged over the orders of the differences."""
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, START, END, engine.tables, engine.dialect, split="mix")
    _, rows, notes = difference_rows(b, backend.query(b.sql))
    assert [n.code for n in said(notes, backend)] == ["DIFFERENCE_PARTS", "DIFFERENCE_SPLIT"]
    found = answers(con)
    groups = [v for (country, total), v in found.items() if not total]
    whole = found[None, True]

    def kitagawa(s: int, t: int) -> tuple[float, float]:
        big = [(sum(g[x][0] for g in groups), sum(g[x][1] for g in groups)) for x in (s, t)]
        mix = rate = 0.0
        for g in groups:
            share = [g[x][1] / big[p][1] for p, x in enumerate((s, t))]
            r = [g[x][0] / g[x][1] for x in (s, t)]
            mix += (share[1] - share[0]) * (r[0] + r[1]) / 2
            rate += (r[1] - r[0]) * (share[0] + share[1]) / 2
        return mix, rate
    want = [[0.0, 0.0], [0.0, 0.0]]
    for order in itertools.permutations(range(2)):
        done = 0
        for i in order:
            m, r = kitagawa(done, done | 1 << i)
            want[i][0] += m / 2
            want[i][1] += r / 2
            done |= 1 << i
    got = [r for r in rows if r[-1]]
    assert [(r[1], r[3]) for r in got] == [(0, None), (1, "mix"), (1, "rate"), (2, "mix"), (2, "rate"), (3, None)]
    assert [r[4] for r in got[1:5]] == pytest.approx([want[0][0], want[0][1], want[1][0], want[1][1]], rel=1e-9, abs=1e-9)
    assert sum(r[4] for r in got[1:5]) == pytest.approx(whole[3][0] / whole[3][1] - whole[0][0] / whole[0][1], rel=1e-9)
    assert all(r[3] is None for r in rows if not r[-1])
    assert min(abs(x) for x in (want[0][0], want[1][0])) > 0.01           # both differences move the mix



DEEP = {"x": "aov * roas"}
DEEP_START = {"measures": ["x"], "formulas": DEEP, "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
DEEP_END = {**DEEP_START, "measures": ["x@paid"], "period": ["2026-02-01", "2026-03-31"]}
# x's pieces, nested as its formulas are: aov's revenue and orders, roas's revenue and spend (revenue twice: a piece
# of each term); their values in each step as the reference evaluator answers them
PIECES = ["aov > revenue", "aov > orders", "roas > revenue", "roas > spend"]
GROUP = ((0, 1), (2, 3))


def admissible(group) -> list[list[int]]:
    """The orders of the pieces that keep each term's pieces together, at every level (Owen's orders of a hierarchy)."""
    if isinstance(group, int):
        return [[group]]
    out = []
    for order in itertools.permutations(group):
        for inner in itertools.product(*(admissible(g) for g in order)):
            out.append([p for part in inner for p in part])
    return out


def test_a_term_that_is_a_formula_splits_again(con, backend):
    """x = aov * roas, against x@paid of February and March: each part split down to revenue, orders and spend under
    aov and under roas. Against the definition: every order of the two differences and, within each, every order of the
    pieces that keeps a term's pieces together; a term's pieces add up to what the term gets, and the flat Shapley value
    of the four pieces (which ignores the terms) gives other numbers."""
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, DEEP_START, DEEP_END, engine.tables, engine.dialect, split="formula")
    _, rows, notes = difference_rows(b, backend.query(b.sql))
    assert "a term that is a formula split by its own terms" in next(n for n in notes if n.code == "DIFFERENCE_SPLIT")
    ev = Evaluator(with_roles(load(MODEL)), con)
    values = []
    for on in range(4):
        m = "@paid" if on & 1 else ""
        r = ev.answer({"measures": [f"revenue{m}", f"orders{m}", f"spend{m}"], "period": (DEEP_END if on & 2 else DEEP_START)["period"], "as_of": AS_OF})[0]
        values.append([float(r[0]), float(r[1]), float(r[0]), float(r[2])])

    def f(x):
        return x[0] / x[1] * (x[2] / x[3])

    def by_orders(orders) -> list[list[float]]:
        parts = [[0.0] * 4 for _ in range(2)]
        count = 0
        for outer in itertools.permutations(range(2)):
            for inner in itertools.product(orders, repeat=2):
                applied = [0] * 4
                before = f([values[applied[j]][j] for j in range(4)])
                for i in outer:
                    for j in inner[i]:
                        applied[j] |= 1 << i
                        after = f([values[applied[j]][j] for j in range(4)])
                        parts[i][j] += after - before
                        before = after
                count += 1
        return [[x / count for x in row] for row in parts]
    want = by_orders(admissible(GROUP))
    got = [r for r in rows if r[0] in (1, 2)]
    assert [(r[0], r[2]) for r in got] == [(i, p) for i in (1, 2) for p in PIECES]
    assert [r[3] for r in got] == pytest.approx([x for row in want for x in row], rel=1e-9, abs=1e-9)
    assert sum(r[3] for r in got) == pytest.approx(rows[-1][3] - rows[0][3], rel=1e-9)
    flat = by_orders([list(o) for o in itertools.permutations(range(4))])
    assert max(abs(a - b) for a, b in zip([x for row in want for x in row], [x for row in flat for x in row])) > 1e-3


def test_a_split_goes_down_at_most_so_far(engine):
    """Four levels of formulas, or more than 8 pieces, are refused with the bound; a term with a guard is not split
    further, and the note says so."""
    deep = {"x": "aov - roas", "y": "x * 2", "z": "y + 1"}
    with pytest.raises(QueryError, match="y > x > aov is a formula of measures 3 levels down"):
        compile_difference(engine.model, {"measures": ["z"], "formulas": deep, "as_of": AS_OF}, {"measures": ["z@paid"], "formulas": deep, "as_of": AS_OF},
                       split="formula")
    wide = {"w": "revenue + orders + buyers + spend + new_customers + tips + refunds + refunded_amount + carts"}
    with pytest.raises(QueryError, match="goes down to 9 pieces .*at most 8"):
        compile_difference(engine.model, {"measures": ["w"], "formulas": wide, "as_of": AS_OF}, {"measures": ["w@paid"], "formulas": wide, "as_of": AS_OF},
                       split="formula")
    guarded = {"g": "arppu - aov"}
    b = compile_difference(engine.model, {"measures": ["g"], "formulas": guarded, "as_of": AS_OF}, {"measures": ["g@paid"], "formulas": guarded, "as_of": AS_OF},
                       split="formula")
    assert b.terms is not None and b.terms.labels == ("arppu", "aov > revenue", "aov > orders")
    assert "not split further: arppu (its guard buyers >= 20 may leave it empty)" in next(n for n in b.notes if n.code == "DIFFERENCE_SPLIT")

def test_a_part_that_cannot_be_split_says_why(con):
    """arppu has a guard (buyers >= 20): by acquisition channel and country some rows have few buyers, the measure is
    empty there in a step, and neither its parts nor their split are given; the note says why."""
    engine = Engine.from_file(MODEL, con=con)
    start = {"measures": ["arppu"], "by": ["acq_channel", "country"], "as_of": AS_OF, "min_group": False}
    result = engine.difference(start, {**start, "measures": ["arppu@paid"]}, split="formula")
    codes = [n.code for n in result.notes]
    assert "DIFFERENCE_SPLIT" in codes and "DIFFERENCE_EMPTY" in codes
    said = [n for n in result.notes if n.code == "DIFFERENCE_SPLIT"][-1]
    assert "are not split: a step has no value of the formula" in said
    split = [r for r in result.rows if r[4] == "revenue"]
    assert split and len(split) < len({r[:2] for r in result.rows})


@pytest.mark.parametrize("start, end, split, said", [
    ({"measures": ["aov"]}, {"measures": ["arpu"]}, "formula", "takes one measure on both sides"),
    ({"measures": ["revenue"]}, {"measures": ["revenue@paid"]}, "formula", "revenue is a base measure"),
    ({"measures": ["revenue@share(paid)"]}, {"measures": ["revenue@share(paid)"], "period": ["2026-01-01", "2026-01-31"]}, "formula", "a share or a comparison"),
    ({"measures": ["f"], "formulas": {"f": "CASE WHEN orders > 0 THEN revenue ELSE 0 END"}}, {"measures": ["f@paid"], "formulas": {"f": "CASE WHEN orders > 0 THEN revenue ELSE 0 END"}},
     "formula", "f uses CASE"),
    ({"measures": ["aov"], "by": ["country"]}, {"measures": ["aov@paid"], "by": ["country"]}, "mix", "give one dimension in `by` and \"totals\": true"),
    ({"measures": ["aov"], "by": ["month"], "totals": True}, {"measures": ["aov@paid"], "by": ["month"], "totals": True}, "mix", "month is a calendar key"),
    ({"measures": ["aov"], "by": ["country"], "totals": True}, {"measures": ["aov@no_whales"], "by": ["country"], "totals": True}, "mix", "trimmed"),
    ({"measures": ["revenue"], "by": ["country"], "totals": True}, {"measures": ["revenue@paid"], "by": ["country"], "totals": True}, "mix", "give `volume`"),
    ({"measures": ["aov"]}, {"measures": ["aov@paid"]}, "terms", "split is \"formula\""),
])
def test_what_a_split_refuses(engine, start, end, split, said):
    with pytest.raises(QueryError, match=said):
        compile_difference(engine.model, {"as_of": AS_OF, "min_group": False, **start}, {"as_of": AS_OF, "min_group": False, **end}, split=split)


def test_a_sum_with_the_model_s_volume_is_not_split_into_mix_and_rate():
    """A sum whose volume the model names is three factors for mix_rate, not the ratio a difference's mix splits: refused."""
    import yaml

    from maratus import build
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["revenue"]["volume"] = "orders"
    ends = [{"measures": [m], "by": ["country"], "totals": True, "as_of": AS_OF, "min_group": False} for m in ("revenue", "revenue@paid")]
    with pytest.raises(QueryError, match="revenue is a sum \\(its volume orders is the model's\\)"):
        compile_difference(build(raw), *ends, split="mix")


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
@pytest.mark.parametrize("split", ["formula", "mix"])
def test_every_dialect_compiles_a_split(engine, dialect, split):
    assert compile_difference(engine.model, START, END, dialect=dialect, split=split).sql


def test_the_command_line_splits(con, tmp_path, capsys):
    from maratus.__main__ import main
    path = tmp_path / "shop.duckdb"
    con.execute(f"ATTACH '{path.as_posix()}' AS f")
    for t in ("orders", "customers", "campaigns"):
        con.execute(f"CREATE TABLE f.{t} AS SELECT * FROM {t}")
    con.execute("DETACH f")
    assert main(["difference", str(MODEL), str(path), "--request", '{"measures": ["aov", "aov@paid"], "as_of": "2026-04-01"}', "--split", "formula"]) == 0
    out = capsys.readouterr().out
    assert "through" in out and "revenue" in out and "orders" in out
    assert Path(MODEL).exists()
