"""Two dimensions at once (docs/design/change.md): the split by a pair of dimensions, a pair as one candidate of the
search, and the decomposition tree. Each period's numbers are the reference evaluator's answers to requests written
out here; the parts are Kitagawa's formulas over them (test_change.kitagawa), the tree's levels rebuilt by hand: each
node's parts are its group's own split (the request filtered to the group) times the group's average share, and they
add up to the group's rate part in the level above."""
from __future__ import annotations

from fractions import Fraction

import pytest
from conftest import MODEL, shop_engine
from reference import Evaluator, with_roles
from test_change import kitagawa, simpson_engine

from maratus import QueryError
from maratus.change import compile_split, split_rows
from maratus.drivers import search, shown
from maratus.model import load
from maratus.tree import tree

AS_OF = "2026-04-01"
MARCH, FEBRUARY = ["2026-03-01", "2026-03-31"], ["2026-02-01", "2026-02-28"]
AOV = {"measures": ["aov"], "period": MARCH, "as_of": AS_OF}


def groups_of(con, by: list[str], a: str, b: str, filters: dict | None = None) -> dict:
    """{key: {0: (a, b), 1: (a, b)}} for February (0) and March (1), the reference evaluator's answers; a key is a
    value, or a tuple of two."""
    out: dict = {}
    for p, period in enumerate((FEBRUARY, MARCH)):
        req = {"measures": ["__a", "__b"], "formulas": {"__a": a, "__b": b}, "period": period, "as_of": AS_OF, "by": by, "min_group": False,
               **({"filters": filters} if filters else {})}
        for row in Evaluator(with_roles(load(MODEL)), con).answer(req):
            key = row[0] if len(by) == 1 else tuple(row[:len(by)])
            va, vb = row[len(by):len(by) + 2]
            out.setdefault(key, {0: (Fraction(0), Fraction(0)), 1: (Fraction(0), Fraction(0))})[p] = (Fraction(float(va or 0)), Fraction(float(vb or 0)))
    return {k: v for k, v in out.items() if any(v[p][0] or v[p][1] for p in (0, 1))}


def run(backend, engine, request, dimension, volume=None):
    s = compile_split(engine.model, request, dimension, None, volume, engine.tables, engine.dialect)
    return split_rows(s, backend.query(s.sql))


def test_a_group_of_two_dimensions(con, backend):
    """aov by the pairs of country and channel: one row per pair with both key columns, the parts Kitagawa's over the
    pairs' numbers by hand; they add up to the change, which is the one the split by either dimension alone gives."""
    engine = shop_engine(backend.name)
    o = run(backend, engine, AOV, ["country", "channel"])
    assert o.columns[:3] == ("country", "channel", "start")
    want = kitagawa(groups_of(con, ["country", "channel"], "revenue", "orders"), 0, 1)
    rows = {(r[0], r[1]): r for r in o.rows if not r[-1]}
    assert set(rows) == set(want) and len(want) > 4
    for key, parts in want.items():
        assert rows[key][6:8] == (pytest.approx([float(x) for x in parts], rel=1e-9, abs=1e-9) if parts else [None, None]), key
    total = o.rows[-1]
    assert total[:2] == (None, None) and total[6] + total[7] == pytest.approx(total[8], rel=1e-9)
    assert total[8] == pytest.approx(run(backend, engine, AOV, "country").rows[-1][7], rel=1e-12)


@pytest.mark.parametrize("dimension, said", [
    (["country", "channel", "status"], "at most 2 names"),
    (["country", "country"], "country is named twice"),
    (["country", "month"], "month is a calendar key"),
    (3, "the dimension is a name"),
])
def test_what_a_pair_refuses(engine, dimension, said):
    with pytest.raises(QueryError, match=said):
        compile_split(engine.model, AOV, dimension)


def test_a_pair_is_one_candidate_of_the_search(con, backend):
    """drivers with a pair in `dimensions`: its row named after both, its mix and rate the pair split's totals, its top
    group shown as both values."""
    engine = shop_engine(backend.name)
    found = search(engine.model, AOV, lambda d: compile_split(engine.model, AOV, d, None, None, engine.tables, engine.dialect, None, 50), backend.query,
                   dimensions=[["country", "channel"], "status"], min_share=0)
    rows = {r[0]: r for r in found.rows}
    pair = rows["country, channel"]
    total = run(backend, engine, AOV, ["country", "channel"]).rows[-1]
    assert pair[1] == len(groups_of(con, ["country", "channel"], "revenue", "orders"))
    assert pair[2:4] == (pytest.approx(total[6], rel=1e-9), pytest.approx(total[7], rel=1e-9))
    assert ", " in pair[4]
    with pytest.raises(QueryError, match="not a dimension's name nor a pair"):
        search(engine.model, AOV, lambda d: compile_split(engine.model, AOV, d), backend.query, dimensions=[["country", "channel", "status"]])


def _share_parts(groups: dict) -> dict:
    """Each group's average share of b over the two periods and its rate in both, by hand."""
    big_b = {p: sum(g[p][1] for g in groups.values()) for p in (0, 1)}
    out = {}
    for key, g in groups.items():
        if g[0][1] and g[1][1]:
            out[key] = ((g[0][1] / big_b[0] + g[1][1] / big_b[1]) / 2, g[0][0] / g[0][1], g[1][0] / g[1][1])
    return out


def test_the_tree_adds_up_level_by_level(con, backend):
    """The tree of aov's change over country, acq_channel, channel and status, two levels, two branches: the root's
    mix and rate are Kitagawa's by its dimension; each node below is a group of it whose rate part goes the way of the
    change, its weight the group's average share, its start and end the group's own aov, its mix and rate Kitagawa's
    within the group (the request filtered to it) times the weight, and its part the group's rate part; the nodes'
    parts and the other groups' rate parts add up to the root's rate. A node's dimension is not the root's."""
    engine = shop_engine(backend.name)
    dims = ["country", "acq_channel", "channel", "status"]
    found = tree(engine.model, AOV, lambda body, volume, d: compile_split(engine.model, body, d, None, volume, engine.tables, engine.dialect, None, 50),
                 backend.query, None, dims, depth=2, branches=2)
    assert found.columns == ("level", "node", "dimension", "groups", "start", "end", "weight", "mix", "rate", "part", "top", "top_lift", "explained")
    root, children = found.rows[0], found.rows[1:]
    assert root[:2] == (0, "(all)") and root[6] == 1.0
    d = root[2]
    groups = groups_of(con, [d], "revenue", "orders")
    want = kitagawa(groups, 0, 1)
    mix, rate = (sum(float(p[j]) for p in want.values() if p) for j in (0, 1))
    assert (root[7], root[8]) == (pytest.approx(mix, rel=1e-9), pytest.approx(rate, rel=1e-9))
    assert root[9] == pytest.approx(root[7] + root[8], rel=1e-9)
    assert children and all(c[0] == 1 and c[1].startswith(f"{d} = ") for c in children) and len(children) <= 2
    shares = _share_parts(groups)
    expanded = 0.0
    for c in children:
        value = c[1].removeprefix(f"{d} = ")
        key = next(k for k in shares if shown(k) == value)
        w, r0, r1 = shares[key]
        assert c[6] == pytest.approx(float(w), rel=1e-9) and (c[4], c[5]) == (pytest.approx(float(r0)), pytest.approx(float(r1)))
        assert c[9] == pytest.approx(float(w * (r1 - r0)), rel=1e-9)
        assert c[9] * root[9] > 0 and abs(c[9]) >= 0.1 * abs(root[9])
        if c[2] is not None:
            assert c[2] != d
            inner = kitagawa(groups_of(con, [c[2]], "revenue", "orders", {d: {"empty": True} if key is None else [key]}), 0, 1)
            imix, irate = (sum(float(p[j]) for p in inner.values() if p) for j in (0, 1))
            assert (c[7], c[8]) == (pytest.approx(float(w) * imix, rel=1e-9, abs=1e-9), pytest.approx(float(w) * irate, rel=1e-9, abs=1e-9))
            assert c[7] + c[8] == pytest.approx(c[9], rel=1e-9)
        expanded += c[9]
        shares.pop(key)
    rest = sum(float(w * (r1 - r0)) for w, r0, r1 in shares.values())
    assert expanded + rest == pytest.approx(root[8], rel=1e-9)
    assert [n.code for n in found.notes][-1] == "DRIVERS_TREE"


def test_a_tree_of_a_sum_against_its_volume(con, backend):
    """revenue against orders: the root has the volume part; a node's measure is its group's revenue per order (its
    start and end), its weight Das Gupta's weight of the group's rate, its part the group's rate part."""
    engine = shop_engine(backend.name)
    req = {"measures": ["revenue"], "period": MARCH, "as_of": AS_OF}
    found = tree(engine.model, req, lambda body, volume, d: compile_split(engine.model, body, d, None, volume, engine.tables, engine.dialect, None, 50),
                 backend.query, "orders", ["acq_channel", "country", "status"], depth=2, branches=1)
    assert found.columns[7:11] == ("volume", "mix", "rate", "part")
    root = found.rows[0]
    assert root[7] + root[8] + root[9] == pytest.approx(root[10], rel=1e-9)
    groups = groups_of(con, [root[2]], "revenue", "orders")
    v = {p: sum(g[p][1] for g in groups.values()) for p in (0, 1)}
    for c in found.rows[1:]:
        key = next(k for k in groups if shown(k) == c[1].removeprefix(f"{root[2]} = "))
        g = groups[key]
        s0, s1, r0, r1 = g[0][1] / v[0], g[1][1] / v[1], g[0][0] / g[0][1], g[1][0] / g[1][1]
        weight = (v[0] * s0 + v[1] * s1) / 3 + (v[0] * s1 + v[1] * s0) / 6
        assert (c[4], c[5], c[6]) == (pytest.approx(float(r0)), pytest.approx(float(r1)), pytest.approx(float(weight), rel=1e-9))
        assert c[7] is None and c[10] == pytest.approx(float(weight * (r1 - r0)), rel=1e-9)
        if c[2] is not None:
            assert c[8] + c[9] == pytest.approx(c[10], rel=1e-9)


def test_the_bounds_of_a_tree(con, backend):
    """depth 1 is the root alone; max_statements stops the search and names the nodes not searched; the bounds are
    checked."""
    engine = shop_engine(backend.name)
    compile = lambda body, volume, d: compile_split(engine.model, body, d, None, volume, engine.tables, engine.dialect, None, 50)
    dims = ["country", "acq_channel", "channel", "status"]
    assert len(tree(engine.model, AOV, compile, backend.query, None, dims, depth=1).rows) == 1
    cut = tree(engine.model, AOV, compile, backend.query, None, dims, depth=2, max_statements=5)
    assert len(cut.sql.split(";\n")) == 5
    note = next(n for n in cut.notes if n.code == "DRIVERS_CUT")
    assert "max_statements (5) reached" in note and "not searched" in note
    for kw, said in (({"depth": 4}, "depth is a whole number from 1 to 3"), ({"branches": 0}, "branches is a whole number from 1 to 5"),
                     ({"max_statements": True}, "max_statements")):
        with pytest.raises(QueryError, match=said):
            tree(engine.model, AOV, compile, backend.query, None, dims, **kw)


def test_simpson_s_tree_stops_where_the_change_is_mix(con, backend):
    """On SIMPSON the whole fall is the mix of countries (every country's own aov rose): no group's rate part goes the
    way of the change, so the tree has its root only."""
    engine = simpson_engine(con, backend)
    found = tree(engine.model, AOV, lambda body, volume, d: compile_split(engine.model, body, d, None, volume, engine.tables, engine.dialect, None, 50),
                 backend.query, None, ["country", "status"])
    assert [r[:3] for r in found.rows] == [(0, "(all)", "country")]


def test_a_node_whose_filter_cuts_otherwise_is_not_split():
    """A node whose whole, filtered to its group, is not the group's numbers says so and is not split."""
    from maratus.change import Outcome, Side
    from maratus.drivers import Scan
    from maratus.tree import Node, _differs
    f = Fraction
    side = Side((None, None), (f(10), f(20)), (f(5), f(5)))
    node = Node(1, (("country", "DE"),), {}, None, f(1, 2), side, f(1))
    same = Outcome((), (), (), (), None, None, (None, None), None, (), side)
    other = Outcome((), (), (), (), None, None, (None, None), None, (), Side((None, None), (f(10), f(20)), (f(5), f(6))))
    scan = lambda o: Scan((), (), frozenset(), (), (), (), (None, o), 2)
    assert _differs(node, scan(same)) is None
    assert "its denominator is 6 in `period`, the group's 5" in str(_differs(node, scan(other)))
