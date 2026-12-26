"""Many comparisons in a search (docs/design/change.md, "Decisions: many comparisons in a search"): the Benjamini-Hochberg
step-up written out by hand, then `drivers` on data made here, where one real driver (a region's rise) sits among a
dimension of 40 groups that only differ by chance: unadjusted the best of the 40 looks beyond the noise, after the
correction it is not named as a cause; and the regression to the mean of a group that had been the lowest."""
from __future__ import annotations

import math
import random

import pytest
import yaml
from conftest import MODEL  # noqa: F401  (the conftest's fixtures)
from test_change_noise import AS_OF, MARCH, drivers_of

from maratus import Engine, build
from maratus.fdr import correct, p_value

MODEL_YAML = """
name: fdr
tables:
  users: {key: user_id}
entity: {table: users, key: user_id, anchor: first_date}
facts:
  visits: {table: visits, date: d, entity: user_id}
dimensions:
  region: {table: users}
  cell: {table: users}
  tier: {table: users}
measures:
  visits: {fact: visits, agg: count}
  buys: {fact: visits, agg: sum, expr: bought}
  conversion: {expr: "buys / nullif(visits, 0)"}
"""
REQUEST = {"measures": ["conversion"], "period": MARCH, "as_of": AS_OF}


def test_the_step_up_by_hand():
    """Ten p-values, alpha 0.05: the sorted p_(k) are compared with k * 0.05 / 10, the largest k that passes admits
    every smaller p-value (k=4: 0.012 <= 0.02 passes; k=5: 0.04 > 0.025 and k=6: 0.041 > 0.03 fail)."""
    ps = [0.9, 0.004, 0.012, 0.041, 0.0009, 0.3, 0.04, 0.6, 0.0003, 0.7]
    got = correct(ps, 0.05)
    # sorted: 0.0003 .0009 .004 .012 .04 .041 .3 .6 .7 .9; limits k*0.005: .005 .01 .015 .02 .025 .03 .035 .04 .045 .05
    # 0.0003<=.005, .0009<=.01, .004<=.015, .012<=.02 pass; .04>.025, .041>.03 fail: four pass, the threshold is 0.012
    assert got.tried == 10 and got.passing == 4 and got.threshold == 0.012 and got.plain == 6
    assert got.chance == pytest.approx(0.5)
    assert [got.passes(p) for p in (0.0003, 0.012, 0.04)] == [True, True, False]
    # q-values: min over the larger p of p * m / rank: 0.0003*10/1, .0009*10/2, .004*10/3, .012*10/4, .04*10/5=.08, .041*10/6=.0683...
    assert got.q(0.012) == pytest.approx(0.03) and got.q(0.0003) == pytest.approx(0.003) and got.q(0.041) == pytest.approx(0.041 * 10 / 6)
    assert got.q(0.04) == pytest.approx(0.041 * 10 / 6)         # the q-value never exceeds a larger p's: 0.04 * 10 / 5 = 0.08 is cut to it
    assert correct([None, None], 0.05).tried == 0 and correct([0.5], 0.05).passing == 0 and correct([0.04], 0.05).passing == 1


def test_a_p_value_from_an_interval():
    """A 95 % interval of half-width 1.96 around 1.96 touches 0 at its edge: p = 0.05; at 2.576 the 99 % one."""
    assert p_value(1.959964, 1.959964, 0.95) == pytest.approx(0.05, abs=1e-6)
    assert p_value(0.0, 1.0, 0.95) == 1.0 and p_value(1.0, None, 0.95) is None and p_value(1.0, float("nan"), 0.95) is None
    assert p_value(-3.0, 1.0, 0.95) == pytest.approx(math.erfc(3 * 1.959964 / math.sqrt(2)))


def fdr_engine(con, backend, seed: int) -> Engine:
    """2 400 users, three visits a month each, a visit buys with chance 0.2; in March the users of the `real` region (a
    third of them) buy with chance 0.45. `cell`: 40 values, `tier`: 5 values, both independent of the region and of the
    chance, so their groups differ by chance alone."""
    rnd = random.Random(seed)
    users, visits = [], []
    for u in range(2400):
        region = "real" if u % 3 == 0 else "plain" if u % 3 == 1 else "other"
        users.append(f"({u}, '{region}', 'c{(u * 7 + u // 40) % 40:02d}', 't{rnd.randrange(5)}', DATE '2026-01-01')")
        for month in (2, 3):
            p = 0.45 if month == 3 and region == "real" else 0.2
            for j in range(3):
                visits.append(f"({u}, DATE '2026-0{month}-{1 + j + u % 20:02d}', {int(rnd.random() < p)})")
    con.execute("CREATE OR REPLACE TABLE fd_users (user_id INTEGER, region VARCHAR, cell VARCHAR, tier VARCHAR, first_date DATE)")
    con.execute(f"INSERT INTO fd_users VALUES {', '.join(users)}")
    con.execute("CREATE OR REPLACE TABLE fd_visits (user_id INTEGER, d DATE, bought INTEGER)")
    con.execute(f"INSERT INTO fd_visits VALUES {', '.join(visits)}")
    tables = backend.load(["users", "visits"], prefix="fd_") or {"users": "fd_users", "visits": "fd_visits"}
    return Engine(build(yaml.safe_load(MODEL_YAML)), tables, dialect=backend.name)


def rows_of(found) -> dict:
    return {r[0]: dict(zip(found.columns, r)) for r in found.rows}


def test_the_best_of_forty_is_not_named_as_a_cause(con, backend):
    """The region's rise is real; of the 40 cells the best looks beyond its noise unadjusted (about two of forty do at 95 %)
    but not after the correction: its `top_q` is above 0.05 and it explains nothing; with `intervals: false` the search
    has no correction (and no q-value)."""
    e = fdr_engine(con, backend, 18)
    found = drivers_of(e, backend, REQUEST, ["region", "cell"], min_share=0.0)
    rows = rows_of(found)
    assert rows["region"]["top"] == "real" and rows["region"]["top_q"] < 0.001 and rows["region"]["explained"] > 0.5
    cell = rows["cell"]
    assert cell["top_q"] > 0.05 and cell["explained"] == 0
    assert cell["top_lift__low"] > 0 or cell["top_lift__high"] < 0                # beyond the noise by its interval alone
    note = next(n for n in found.notes if n.code == "FDR")
    assert "tried" in str(note) and "would look real by chance" in str(note)
    # the count of the note: 3 regions' lifts + 40 cells' lifts + the 2 mixes, written out
    assert str(note).startswith("drivers: 45 tests tried")
    # the correction by hand over the engine's own lifts and intervals
    plain = drivers_of(e, backend, {**REQUEST, "intervals": False}, ["region", "cell"], min_share=0.0)
    assert "top_q" not in plain.columns and not any(n.code == "FDR" for n in plain.notes)
    assert rows_of(plain)["cell"]["explained"] > 0                                  # without the correction (or the noise) it explains something


def regress_engine(con, backend, low_start: bool) -> Engine:
    """Five shops of 400 users, three visits a month: every shop buys with chance 0.2 in March; in February the shops
    are 0.2 too, except shop s0, whose chance is 0.05 when `low_start` (the lowest at the start, then back to 0.2: a rise)
    and 0.2 otherwise, while its March chance is 0.2 in both: with `low_start` False shop s0 rises from 0.2 to 0.4."""
    rnd = random.Random(11)
    users, visits = [], []
    for u in range(2000):
        shop = f"s{u % 5}"
        users.append(f"({u}, 'real', '{shop}', 't0', DATE '2026-01-01')")
        for month in (2, 3):
            p = 0.2
            if shop == "s0":
                p = (0.05 if low_start else 0.2) if month == 2 else (0.2 if low_start else 0.4)
            for j in range(3):
                visits.append(f"({u}, DATE '2026-0{month}-{1 + j + u % 20:02d}', {int(rnd.random() < p)})")
    con.execute("CREATE OR REPLACE TABLE fr_users (user_id INTEGER, region VARCHAR, cell VARCHAR, tier VARCHAR, first_date DATE)")
    con.execute(f"INSERT INTO fr_users VALUES {', '.join(users)}")
    con.execute("CREATE OR REPLACE TABLE fr_visits (user_id INTEGER, d DATE, bought INTEGER)")
    con.execute(f"INSERT INTO fr_visits VALUES {', '.join(visits)}")
    tables = backend.load(["users", "visits"], prefix="fr_") or {"users": "fr_users", "visits": "fr_visits"}
    return Engine(build(yaml.safe_load(MODEL_YAML)), tables, dialect=backend.name)


def test_the_lowest_recovering_is_noted_as_expected(con, backend):
    """Shop s0 rises from 0.05 to 0.2, the others stay at 0.2: it is the top group and was the lowest at the start, so
    REGRESSION_TO_MEAN names it; when it rises from 0.2 to 0.4 (not the lowest at the start, all shops equal) it does not."""
    low = drivers_of(regress_engine(con, backend, True), backend, REQUEST, ["cell"], min_share=0.0)
    note = next((n for n in low.notes if n.code == "REGRESSION_TO_MEAN"), None)
    assert rows_of(low)["cell"]["top"] == "s0" and note is not None and "cell = s0" in str(note)
    flat = drivers_of(regress_engine(con, backend, False), backend, REQUEST, ["cell"], min_share=0.0)
    assert rows_of(flat)["cell"]["top"] == "s0" and not any(n.code == "REGRESSION_TO_MEAN" for n in flat.notes)
