"""The noise of a split and of a group's lift (docs/design/change.md, "Decisions: the noise of a group's lift"). The
intervals against a computation written out here: each entity's totals per group and period from the reference
evaluator (a request by the dimension and the entity's key), each number's gradient by central differences of
Kitagawa's and Das Gupta's formulas (test_change), V the sum over the entities of the gradient times their totals,
squared; and the change's interval against the engine's own `@delta` of a shift, another machinery. The search and the
tree on data made here, where one group's rise is beyond the noise and another's is not."""
from __future__ import annotations

import math
import random
import re

import pytest
import yaml
from conftest import MODEL, shop_engine
from reference import Evaluator, with_roles
from test_change import das_gupta, kitagawa

from maratus import Engine, QueryError, build
from maratus.change import compile_split, split_rows
from maratus.drivers import checked, search
from maratus.features import entity_key
from maratus.model import load
from maratus.tree import tree

AS_OF = "2026-04-01"
MARCH, FEBRUARY = ["2026-03-01", "2026-03-31"], ["2026-02-01", "2026-02-28"]
AOV = {"measures": ["aov"], "period": MARCH, "as_of": AS_OF, "intervals": True}
Z = 1.959963984540054


def run(backend, engine, request, dimension, volume=None):
    s = compile_split(engine.model, request, dimension, None, volume, engine.tables, engine.dialect)
    return split_rows(s, backend.query(s.sql))


def entity_totals(con, dims: list[str], a: str, b: str) -> dict:
    """{(group, entity): [a in February, b in February, a in March, b in March]}, the reference evaluator's answers by the
    dimension(s) and the entity's key."""
    model, ent = entity_key(load(MODEL))
    out: dict = {}
    for p, period in enumerate((FEBRUARY, MARCH)):
        req = {"measures": ["__a", "__b"], "formulas": {"__a": a, "__b": b}, "period": period, "as_of": AS_OF, "by": [*dims, ent], "min_group": False}
        for row in Evaluator(with_roles(model), con).answer(req):
            w = len(dims)
            key = row[0] if w == 1 else tuple(row[:w])
            x = out.setdefault((key, row[w]), [0.0] * 4)
            x[2 * p], x[2 * p + 1] = float(row[w + 1] or 0), float(row[w + 2] or 0)
    return out


def numbers(groups: dict, k: int) -> dict:
    """Every number of a split written out: (group, j) its part j, (group, "part"), (group, "lift"); ("total", j) and
    ("total", "change")."""
    split = kitagawa if k == 2 else das_gupta
    g = {key: {0: (x[0], x[1]), 1: (x[2], x[3])} for key, x in groups.items()}
    parts = split(g, 0, 1)
    out: dict = {}
    for key, p in parts.items():
        if p is not None:
            out.update({(key, j): v for j, v in enumerate(p)})
            out[(key, "part")] = sum(p)
    for j in range(k):
        out[("total", j)] = sum(p[j] for p in parts.values() if p is not None)
    big = [sum(x[c] for x in groups.values()) for c in range(4)]
    out[("total", "change")] = big[2] / big[3] - big[0] / big[1] if k == 2 else big[2] - big[0]
    if k == 2:       # the lift: the rate part against the rest's, each group's weight its average share
        both = {key: (x[1] / big[1] + x[3] / big[3]) / 2 for key, x in groups.items() if x[1] and x[3] and parts[key] is not None}
        weights, rates = sum(both.values()), sum(parts[key][1] for key in both)
        for key, w in both.items():
            u = w / weights
            out[(key, "lift")] = (parts[key][1] - u * rates) / (1 - u)
    return out


def halves(totals: dict, k: int) -> dict:
    """Each number's half-width z sqrt(V), V = sum over the entities of (gradient . the entity's totals)^2, the gradient
    by central differences."""
    groups: dict = {}
    for (key, _), x in totals.items():
        groups.setdefault(key, [0.0] * 4)
        groups[key] = [s + v for s, v in zip(groups[key], x)]
    base = numbers(groups, k)
    grads: dict = {name: {} for name in base}
    for key in groups:
        for c in range(4):
            if not any(x[c] for (g, _), x in totals.items() if g == key):
                continue          # no entity has this component: its derivative is multiplied by 0
            h = 1e-5 * max(1.0, abs(groups[key][c]))
            up = {g: list(x) for g, x in groups.items()}
            down = {g: list(x) for g, x in groups.items()}
            up[key][c] += h
            down[key][c] -= h
            hi, lo = numbers(up, k), numbers(down, k)
            for name in base:
                grads[name][(key, c)] = (hi[name] - lo[name]) / (2 * h)
    out = {}
    for name, grad in grads.items():
        per_entity: dict = {}
        for (key, e), x in totals.items():
            per_entity[e] = per_entity.get(e, 0.0) + sum(grad.get((key, c), 0.0) * x[c] for c in range(4))
        out[name] = Z * math.sqrt(sum(v * v for v in per_entity.values()))
    return out


@pytest.mark.parametrize("dims, a, b, volume", [
    (["country", "channel"], "revenue", "orders", None),       # a customer's orders in several channels: the groups' noise tied
    (["status"], "revenue", "orders", "orders"),               # a sum against its volume: volume, mix and rate
    (["orders_d7"], "revenue", "orders", None),                # a key that is a number: the stack's empty keys are of its type
])
def test_every_interval_against_the_entities_totals_by_hand(con, backend, dims, a, b, volume):
    engine = shop_engine(backend.name)
    body = {**AOV, "measures": [a if volume else "aov"]}
    o = run(backend, engine, body, dims, volume)
    k = 3 if volume else 2
    want = halves(entity_totals(con, dims, a, b), k)
    assert o.noise is not None and o.noise.why is None
    checked = 0
    for n, key in enumerate(o.keys):
        if o.noise.parts[n] is None:
            continue
        for j, got in enumerate(o.noise.parts[n]):
            assert got == pytest.approx(want[(key, j if j < k else "part")], rel=1e-5, abs=1e-9), (key, j)
            checked += 1
        if k == 2 and (key, "lift") in want:
            assert o.noise.lifts[n] == pytest.approx(want[(key, "lift")], rel=1e-5, abs=1e-9), key
            checked += 1
    for j in range(k):
        assert o.noise.total[j] == pytest.approx(want[("total", j)], rel=1e-5, abs=1e-9)
    assert o.noise.total[k] == pytest.approx(want[("total", "change")], rel=1e-5)
    assert checked >= 8
    row = o.rows[0]          # the columns: each part's value -+ its half-width
    lows = dict(zip(o.columns, row))
    assert lows["rate__low"] == pytest.approx(lows["rate"] - o.noise.parts[0][k - 1]) and lows["rate__high"] == pytest.approx(lows["rate"] + o.noise.parts[0][k - 1])


@pytest.mark.parametrize("measure, volume", [("aov", None), ("revenue", "orders")])
def test_the_change_s_interval_is_the_shifted_delta_s(con, backend, measure, volume):
    """The totals row's part (the change) has the interval the engine gives `m@delta(-1, month)` with `intervals`:
    the delta method over the same entities' totals, another statement, another code."""
    engine = shop_engine(backend.name)
    o = run(backend, engine, {**AOV, "measures": [measure]}, "channel", volume)
    total = dict(zip(o.columns, o.rows[-1]))
    delta = f"{measure}@delta(-1, month)"
    q = engine.compile({"measures": [delta], "period": MARCH, "as_of": AS_OF, "intervals": True})
    want = backend.query(q.sql)[0]
    assert total["part"] == pytest.approx(want[0], rel=1e-9)
    assert (total["part__low"], total["part__high"]) == (pytest.approx(want[1], rel=1e-9), pytest.approx(want[2], rel=1e-9))


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "mssql", "oracle"])
def test_no_column_of_the_stack_is_an_untyped_null(engine, dialect):
    """PostgreSQL takes a column of untyped NULLs for text and stacks it with no flag, number or date."""
    sql = compile_split(engine.model, AOV, "country", None, None, engine.tables, dialect).sql
    assert "__noise" in sql and not re.search(r"\bNULL AS\s+[\"\[]?__", sql)


def test_what_the_noise_of_a_split_refuses_or_leaves_without_interval(con, backend, engine):
    with pytest.raises(QueryError, match="the bootstrap's replicates are not taken"):
        compile_split(engine.model, {**AOV, "intervals": {"bootstrap": 50}}, "country")
    e = shop_engine(backend.name)
    o = run(backend, e, {**AOV, "measures": ["roas"]}, "channel")
    assert o.noise is not None and "spend is of a fact without an entity" in str(o.noise.why)
    assert all(r[o.columns.index("mix__low")] is None for r in o.rows)
    assert any(n.code == "NOISE" and "no interval" in str(n) for n in o.notes)
    plain = run(backend, e, {**AOV, "intervals": False}, "country")
    assert plain.noise is None and "mix__low" not in plain.columns


NOISY = """
name: noisy
tables:
  users: {key: user_id}
entity: {table: users, key: user_id, anchor: first_date}
facts:
  visits: {table: visits, date: d, entity: user_id}
dimensions:
  region: {table: users}
  device: {table: visits}
measures:
  visits: {fact: visits, agg: count}
  buys: {fact: visits, agg: sum, expr: bought}
  conversion: {expr: "buys / nullif(visits, 0)"}
"""


def noisy_engine(con, backend) -> Engine:
    """1 200 users, three visits a month each, on the web or the app at random: in the north and the south a visit buys
    with chance 0.2 in February; in March the south's chance is 0.45 (a rise far beyond the noise of 600 users), and
    six users of a tiny region, whose chance is 0.2 then 0.6, rise as much by their values and nowhere near beyond
    their noise."""
    rnd = random.Random(20261215)
    users, visits = [], []
    for u in range(1206):
        region = "north" if u < 600 else "south" if u < 1200 else "tiny"
        users.append(f"({u}, '{region}', DATE '2026-01-01')")
        for month, day0 in ((2, 1), (3, 1)):
            p = 0.2 if month == 2 or region == "north" else 0.45 if region == "south" else 0.6
            for j in range(3):
                visits.append(f"({u}, DATE '2026-0{month}-{day0 + j + u % 20:02d}', '{rnd.choice(['web', 'app'])}', {int(rnd.random() < p)})")
    con.execute("CREATE OR REPLACE TABLE nz_users (user_id INTEGER, region VARCHAR, first_date DATE)")
    con.execute(f"INSERT INTO nz_users VALUES {', '.join(users)}")
    con.execute("CREATE OR REPLACE TABLE nz_visits (user_id INTEGER, d DATE, device VARCHAR, bought INTEGER)")
    con.execute(f"INSERT INTO nz_visits VALUES {', '.join(visits)}")
    tables = backend.load(["users", "visits"], prefix="nz_") or {"users": "nz_users", "visits": "nz_visits"}
    return Engine(build(yaml.safe_load(NOISY)), tables, dialect=backend.name)


def drivers_of(engine: Engine, backend, request: dict, dims: list[str], min_share: float = 0.1):
    """drivers as the engine runs it (the noise checked by default), on the backend."""
    body = checked(engine.model, request)
    return search(engine.model, body, lambda d: compile_split(engine.model, body, d, None, None, engine.tables, engine.dialect, None, 50),
                  backend.query, dimensions=dims, min_share=min_share)


def test_a_driver_beyond_the_noise_is_ranked(con, backend):
    """The south's rise is beyond the noise: region is ranked, the south its top group, its lift's interval clear of 0;
    device moves nothing beyond the noise and is not ranked."""
    e = noisy_engine(con, backend)
    req = {"measures": ["conversion"], "period": MARCH, "as_of": AS_OF}
    found = drivers_of(e, backend, req, ["region", "device"])
    rows = {r[0]: dict(zip(found.columns, r)) for r in found.rows}
    assert set(rows) == {"region"}
    region = rows["region"]
    assert region["top"] == "south" and region["top_lift__low"] > 0 and region["explained"] > 0.5
    assert {n.code for n in found.notes} >= {"NOISE", "DRIVERS_CHANGE"}
    low = drivers_of(e, backend, req, ["region", "device"], min_share=0.01)      # device explains 0.07 by its values, nothing beyond the noise
    assert [r[0] for r in low.rows] == ["region"]
    assert "device (0.07 by its values, 0.00 beyond the noise)" in str(next(n for n in low.notes if n.code == "WITHIN_NOISE"))


def test_a_driver_within_the_noise_is_named_not_ranked(con, backend):
    """On the shop's few hundred customers the average order's rise is within the noise: no dimension is ranked by
    default, each that explains it by its values is named in WITHIN_NOISE; with `intervals: false` they are ranked."""
    engine = shop_engine(backend.name)
    req = {"measures": ["aov"], "period": MARCH, "as_of": AS_OF}
    dims = ["country", "acq_channel", "status"]
    found = drivers_of(engine, backend, req, dims)
    assert found.rows == ()
    within = next(n for n in found.notes if n.code == "WITHIN_NOISE")
    assert "the change itself" in str(within) and all(d in str(within) for d in dims)
    plain = drivers_of(engine, backend, {**req, "intervals": False}, dims)
    assert {r[0] for r in plain.rows} == set(dims) and not any(n.code == "WITHIN_NOISE" for n in plain.notes)


def test_the_tree_goes_down_only_beyond_the_noise(con, backend):
    """With min_share 0.01 the tiny region's rise and the north's drift would go down by their values; their rate parts
    hold 0, so only the south is split, and a note names the other two with their intervals. Each row's part interval
    is its group's rate part's in the level above."""
    e = noisy_engine(con, backend)
    body = checked(e.model, {"measures": ["conversion"], "period": MARCH, "as_of": AS_OF})
    found = tree(e.model, body, lambda b, p, d: compile_split(e.model, b, d, None, p, e.tables, e.dialect, None, 50), backend.query,
                 dimensions=["region", "device"], min_share=0.01, branches=3)
    rows = [dict(zip(found.columns, r)) for r in found.rows]
    assert [r["node"] for r in rows] == ["(all)", "region = south"]
    within = next(n for n in found.notes if n.code == "WITHIN_NOISE" and "drivers_tree" in str(n))
    assert "region = tiny" in str(within) and "region = north" in str(within)
    root = run(backend, e, {**body}, "region")
    south = dict(zip(root.columns, next(r for r in root.rows if r[0] == "south")))
    assert (rows[1]["part__low"], rows[1]["part__high"]) == (pytest.approx(south["rate__low"], rel=1e-9), pytest.approx(south["rate__high"], rel=1e-9))
    assert rows[1]["part__low"] > 0


def test_a_search_reads_the_entities_only_for_a_candidate_it_can_split(con, backend):
    """By hand: region has three groups (north, south, tiny), device two (web, app). With max_groups = 2 the region is
    past the bound: its answers are read, alone, and nothing is read per user for it. The device is read twice, the
    answers first and then the users' totals. What the two readings give is what the one statement of the split gives,
    bit for bit in the rows that are not sums."""
    e = noisy_engine(con, backend)
    body = checked(e.model, {"measures": ["conversion"], "period": MARCH, "as_of": AS_OF})
    ran: list[str] = []

    def reading(sql: str):
        ran.append(sql)
        return backend.query(sql)

    def compiled(d):
        return compile_split(e.model, body, d, None, None, e.tables, e.dialect, None, 2)

    found = search(e.model, body, compiled, reading, dimensions=["region", "device"], min_share=0.01)
    assert len(ran) == 3 and "__noise" not in ran[0] and "__noise" not in ran[1] and "__noise" in ran[2]
    assert "region" in str(next(n for n in found.notes if n.code == "DRIVERS_SKIPPED")) and "more than 2 groups" in str(found.notes)
    s = compiled("device")
    assert s.apart is not None
    together, apart = split_rows(s, backend.query(s.sql)), split_rows(s, [*backend.query(s.apart[0]), *backend.query(s.apart[1])])
    assert together.noise is not None and apart.noise is not None and apart.noise.why is None
    assert apart.keys == together.keys and apart.noise.total == pytest.approx(together.noise.total, rel=1e-9)
    assert [x for p in apart.noise.parts if p for x in p] == pytest.approx([x for p in together.noise.parts if p for x in p], rel=1e-9)
    assert compile_split(e.model, body, "device", None, None, e.tables, e.dialect).apart is None       # mix_rate: one statement
