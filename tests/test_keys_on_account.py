"""Every sum and count of the test model by every key: where the rows of the answer add up to less, or more, than the number without a breakdown, a note says why.

The audit of 26 December 2026 asked it first: of 5,326 answers 40 differed in silence, all of them by a cohort, whose rows dated before the customer came nobody told of
(DATED_BEFORE_ANCHOR now does; without it this fails). By a cohort key the numbers in the notes must cover what is missing, so that one note does not speak for another's
rows. A whole that does not add up by its nature (a distinct count, an average, a level) is not asked; nor what a filter leaves out: tests/test_rows_on_account.py asks it row by row."""
from __future__ import annotations

import os
import re

import duckdb
import pytest
import test_differential as drawn
from conftest import DATA

from maratus import Engine, ModelError, QueryError

MODEL = drawn.DIFF_MODEL
MEASURES = [n for n, x in MODEL.measures.items() if x.agg in ("sum", "count") and not x.of and not x.guard and not x.funnel and x.places is None and x.on in (None, "started", "ended")]
KEYS = [*drawn.BY, "year"]
COHORTS = [k for k in KEYS if k.startswith("cohort_")]
SAID = {"NO_LINK", "NO_ROWS", "WHOLE_TABLE",                                    # no way from the rows to the key
        "MANY_VALUES", "ARRIVALS",                                             # a row in several groups, or on another day
        "LIFE_UNBOUNDED", "DATED_BEFORE_ANCHOR", "ROWS_WITHOUT_DATE", "ROWS_WITHOUT_ENTITY"}      # rows in no group
UNTOLD = {"visits_n": 3}            # visits of nobody: the profile does not count the rows without an entity of a table of groups yet
PARTS = 12
QUICK = os.environ.get("DIFFTEST") == "quick"        # one pair in six, and every cohort key


@pytest.fixture(scope="module")
def engine():
    con = duckdb.connect()
    con.execute(DATA)
    con.execute(drawn.DIRT)
    yield Engine(MODEL, con=con)
    con.close()


def added(rows) -> float:
    return float(sum(r[-1] or 0 for r in rows))


@pytest.mark.parametrize("part", range(PARTS))
def test_what_a_breakdown_leaves_out_of_the_whole_is_said(engine, part):
    pairs = [(m, k) for i, (m, k) in enumerate((m, k) for k in KEYS for m in MEASURES) if not QUICK or i % 6 == 0 or k in COHORTS][part::PARTS]
    silent, answered, whole = [], 0, {}
    for m, k in pairs:
        q = {"measures": [m], "as_of": "2026-04-20"}
        try:
            if m not in whole:
                whole[m] = added(engine.run(q).rows)
            r = engine.run({**q, "by": [k]})
        except (QueryError, ModelError):
            continue
        answered += 1
        codes = {n.code for n in r.notes}
        if added(r.rows) != pytest.approx(whole[m], rel=1e-6, abs=1e-6) and not codes & SAID:
            silent.append(f"{m} by {k}: {added(r.rows)} of {whole[m]}, notes {sorted(codes)}")
    assert not silent, "\n".join(silent)
    assert answered > 0.9 * len(pairs)


@pytest.mark.parametrize("measure", [m for m in MEASURES if MODEL.measures[m].agg == "count" and MODEL.measures[m].on != "started"
                                     and (f := MODEL.facts[str(MODEL.measures[m].fact)]).entity and f.date])
def test_the_notes_of_a_cohort_count_what_is_missing(engine, measure):
    """Over the whole history: a row may be missing for two reasons, so the numbers may add up to more, never to less."""
    q = {"measures": [measure], "as_of": "2030-01-01"}
    r = engine.run({**q, "by": ["cohort_month"]})
    missing = added(engine.run(q).rows) - added(r.rows)
    told = sum(int(x.replace(",", "")) for n in r.notes if n.code in ("DATED_BEFORE_ANCHOR", "ROWS_WITHOUT_DATE", "ROWS_WITHOUT_ENTITY") for x in re.findall(r"([\d,]+) rows? (?:is|are|has|have|ends?)\b", n))
    assert missing <= told + UNTOLD.get(measure, 0), [str(n) for n in r.notes]
    assert missing or MODEL.measures[measure].where or not any(n.code == "DATED_BEFORE_ANCHOR" for n in r.notes)
