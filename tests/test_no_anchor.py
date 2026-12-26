"""An entity without `anchor` (docs/design/no-anchor.md; SEMANTICS section 2): a survey's respondents have no day a life starts on. Distinct counts,
nested measures, trims, intervals, samples and dimensions from measures work as for any entity; what reads a life is refused,
by the model at load and by a request, with what to declare."""
from __future__ import annotations

import copy
import datetime as dt
import json
import re

import duckdb
import pytest
from hypothesis import event
from hypothesis import strategies as st
from reference import Data, Refused, Resolver, tree_dims, with_roles
from reference_cells import Evaluator as Cells
from reference_cells import NotCovered
from test_differential import ANCHORS, LIVES, PARTS, PERIODS, RAW, compare, dirty, dirty_backend, requests, sharded, sort_kept, without_formula  # noqa: F401

from maratus import Engine, ModelError, QueryError, build
from maratus.catalog import catalog, request_schema

AS_OF = "2026-03-01"
# Respondent 1 answered four questions with 5, respondent 2 one with 2, respondent 3 two with 1 and 2, respondent 4 none;
# one answer is of a respondent the table does not hold, one of nobody.
TABLES = """
CREATE TABLE respondents AS SELECT * FROM (VALUES (1, 'f'), (2, 'm'), (3, 'f'), (4, 'm')) t(id, sex);
CREATE TABLE answers AS SELECT * FROM (VALUES
  (1, 'q1', 5, DATE '2026-01-05'), (1, 'q2', 5, DATE '2026-01-06'), (1, 'q3', 5, DATE '2026-02-01'), (1, 'q4', 5, DATE '2026-02-02'),
  (2, 'q1', 2, DATE '2026-01-05'), (3, 'q1', 1, DATE '2026-01-05'), (3, 'q2', 2, DATE '2026-02-05'),
  (9, 'q1', 4, DATE '2026-01-07'), (NULL, 'q1', 3, DATE '2026-01-08')) t(respondent, question, score, day)"""
SURVEY = {
    "name": "survey",
    "entity": {"table": "respondents", "key": "id"},
    "facts": {"answers": {"table": "answers", "entity": "respondent"},                        # a survey's answers have no date ...
              "asked": {"table": "respondents", "entity": "id"},
              "dated": {"table": "answers", "date": "day", "entity": "respondent"},           # ... and these have one
              "log": {"table": "answers", "date": "day"}},
    "dimensions": {"sex": {"table": "respondents", "expr": "sex"}, "given": {"measure": "answers"},
                   "given_band": {"measure": "answers", "bins": [0, 1, 3]}, "mean_band": {"measure": "mean_each"}, "visited": {"measure": "visits"}},
    "measures": {"answers": {"fact": "answers", "agg": "count"}, "people": {"fact": "answers", "agg": "count_distinct", "expr": "respondent"},
                 "asked": {"fact": "asked", "agg": "count"}, "mean_score": {"fact": "answers", "agg": "avg", "expr": "score"},
                 "total": {"fact": "answers", "agg": "sum", "expr": "score"}, "mean_each": {"expr": "total / nullif(answers, 0)"},
                 "mean_person": {"agg": "avg", "of": "mean_each", "per": "entity"}, "response": {"expr": "people@known / nullif(asked, 0)"},
                 "visits": {"fact": "dated", "agg": "count"}, "scored": {"fact": "dated", "agg": "sum", "expr": "score"},
                 "logged": {"fact": "log", "agg": "count"}},
    "modifiers": {"no_top1": {"trim": {"measure": "answers", "drop_largest": 1}}, "known": {"where": "{sex} IS NOT NULL"}},
}


@pytest.fixture(scope="module")
def survey():
    con = duckdb.connect()
    con.execute(TABLES)
    yield Engine(build(SURVEY), con=con)
    con.close()


def test_the_respondents_of_a_survey(survey):
    """By hand. The mean of the scores is 32 / 9 = 3.56, that of the respondents (5 + 2 + 1.5 + 4) / 4 = 3.125 (nobody's answer is
    no respondent's); three of the four asked answered. Without the most active one, the answers of 2, 3, 9 and nobody:
    (2 + 1 + 2 + 4 + 3) / 5 = 2.4. A respondent who answered nothing has the value 0, and is in its row: with
    a date read where there is none, every respondent was in the empty one."""
    def rows(**req):
        return [tuple(r) for r in survey.run({"as_of": AS_OF, **req}).rows]
    ((mean, person, share, rest),) = rows(measures=["mean_score", "mean_person", "response", "mean_score@no_top1"])
    assert (mean, person, share, rest) == (pytest.approx(32 / 9), 3.125, 0.75, pytest.approx(2.4))
    assert rows(measures=["asked", "answers"], by=["given"]) == [(0, 1, 0), (1, 1, 1), (2, 1, 2), (4, 1, 4), (None, 0, 2)]
    assert rows(measures=["asked"], by=["given_band"]) == [(0, 1), (1, 2), (3, 1)]
    assert rows(measures=["asked"], by=["mean_band"]) == [(1.5, 1), (2.0, 1), (5.0, 1), (None, 1)]       # a formula per respondent: no answer, no mean
    assert rows(measures=["asked", "mean_person"], by=["sex"]) == [("f", 2, 3.25), ("m", 2, 2.0), (None, 0, 4.0)]


def test_as_of_cuts_the_rows_not_the_entities(survey):
    """As of 31 January respondent 3 has one dated answer, respondent 4 none: a value for each of the four."""
    got = survey.run({"measures": ["asked"], "by": ["visited"], "as_of": "2026-01-31"}).rows
    assert [tuple(r) for r in got] == [(0, 1), (1, 2), (2, 1)]


def test_the_same_as_with_a_day_before_every_row(survey):
    """What reads no life is what it is for an entity whose every life started long ago: intervals of both methods, a sample, a trim,
    like-for-like, a window, a feature table by dates and over a spine with a respondent the table does not hold."""
    survey.con.execute("CREATE OR REPLACE TABLE born AS SELECT *, DATE '1990-01-01' AS since FROM respondents")
    raw = copy.deepcopy(SURVEY)
    raw["entity"]["anchor"] = "since"
    old = Engine(build(raw), tables={"respondents": "born"}, con=survey.con)
    for req in ({"measures": ["mean_score", "people", "total"], "by": ["sex"], "intervals": True, "totals": True},
                {"measures": ["mean_score"], "intervals": {"bootstrap": 40}}, {"measures": ["total", "answers"], "sample": 0.6},
                {"measures": ["mean_score@no_top1", "mean_person"], "by": ["given_band"]},
                {"measures": ["visits@same_entities@relative_change(-1, month)", "scored@last(1, month)"], "by": ["month"]}):
        assert survey.run({"as_of": AS_OF, **req}).rows == old.run({"as_of": AS_OF, **req}).rows, req
    measures = {"measures": ["visits", "scored", "scored@last(30, day)"]}
    for asked in ({"dates": ["2026-01-05", "2026-02-28"]}, {"spine": [(1, "2026-02-01"), (4, "2026-02-01"), (77, "2026-02-01")]}):
        got = survey.features(measures, **asked).rows
        assert got == old.features(measures, **asked).rows and got, asked
    assert [r[-3:] for r in got] == [(2, 10, 10), (0, 0, 0)]        # a respondent without answers: 0, not empty


LIFE = [{"measures": ["visits@D7"]}, {"measures": ["scored@life(0, 23, hour)"]}, {"measures": ["visits"], "by": ["cohort_month"]},
        {"measures": ["visits"], "by": ["life_week"]}, {"measures": ["visits"], "by": ["month", "stage_month"]},
        {"measures": ["visits"], "by": ["month", "lifecycle_month"]}, {"measures": ["visits"], "filters": {"lifecycle_month": "new"}},
        {"measures": ["visits"], "cohort": ["2026-01-01", "2026-01-31"]}, {"measures": ["asked"], "by": ["cohort_month"]},
        {"measures": ["f"], "formulas": {"f": "scored@D7 / nullif(visits, 0)"}}, {"measures": ["f"], "by": ["cohort_month", "life_week"], "formulas": {"f": "survival(visits)"}}]


@pytest.mark.parametrize("req", LIFE, ids=json.dumps)
def test_a_life_is_refused_with_what_to_declare(survey, req):
    with pytest.raises(QueryError, match=r"read from the day each life starts, and the model's entity, respondents, declares none: name a date column .*anchor: "):
        survey.compile({"as_of": AS_OF, **req})
    with pytest.raises(NotCovered):       # the second reference says it, or does not know the words
        Cells(survey.model, survey.con).answer({"as_of": AS_OF, **req})


def test_what_needs_no_anchor_of_the_entity(survey):
    """A window around events starts on them: a respondent's scores of the 7 days up to each answer. Respondent 1: 5 and 10 on 5 and 6
    January, 5 and 10 on 1 and 2 February; 2: 2; 3: 1 and 2, a month apart; 9: 4. A fact without the entity is its own cohort."""
    run = survey.run({"measures": ["scored@each(visits)@life(-6, 0)"], "as_of": AS_OF})
    assert [tuple(r) for r in run.rows] == [(5 + 10 + 5 + 10 + 2 + 1 + 2 + 4,)]
    assert [tuple(r) for r in survey.run({"measures": ["logged"], "by": ["cohort_month"], "as_of": AS_OF}).rows][:1] == [(dt.date(2026, 1, 1), 6)]


@pytest.mark.parametrize("path, value, message", [
    (("measures", "early"), {"expr": "visits@D7"}, "measure early: the life window @D7 is read from the day each life starts"),
    (("measures", "best"), {"agg": "max", "of": "visits", "per": "life_week"}, "measure best: per life_week is read from the day"),
    (("dimensions", "early"), {"measure": "visits@D30"}, "dimension early: the life window @D30 is read from"),
    (("entity", "steps"), {"life_ten": 10}, "entity: steps without `anchor`: .*`anchor: signup_date`"),
    (("entity", "anchors"), {"signup": "since"}, "entity: anchors without `anchor`: name the one"),
    (("rollups",), {"r": {"measures": ["visits"], "cohort": True}}, "rollup r: cohort: the anchor day is read from"),
])
def test_a_model_that_reads_a_life_is_refused_when_loaded(path, value, message):
    raw = copy.deepcopy(SURVEY)
    at = raw
    for k in path[:-1]:
        at = at[k]
    at[path[-1]] = value
    with pytest.raises(ModelError, match=message):
        build(raw)


def test_the_words_a_model_offers(survey):
    """The catalog, the request's schema, `check` and the invariants know no life where nothing starts one."""
    raw = copy.deepcopy(SURVEY)
    raw["facts"].pop("dated")
    for name in ("visits", "scored"):
        raw["measures"].pop(name)
    raw["dimensions"].pop("visited")
    m = build(raw)
    assert not [k for k in catalog(m)["calendar"] if re.match("cohort|life|stage", k)] and "D<n>" not in catalog(m)["built_in_modifiers"]
    assert "D7" not in json.dumps(request_schema(m)).split("definition")[0]
    assert "cohort_month" in catalog(survey.model)["calendar"] and "lifecycle_month" not in catalog(survey.model)["calendar"]     # around events
    said = str(survey.check())
    assert "they form the empty group of the dimensions on respondents" in said and "cohort" not in said, said


def test_an_experiment_of_respondents(survey):
    """The exposure starts the life in a test: an entity without a day of its own takes part, and CUPED has no "was there before"."""
    survey.con.execute("CREATE OR REPLACE TABLE shown AS SELECT * FROM (VALUES (1, 'a', DATE '2026-01-06'), (2, 'b', DATE '2026-01-01'), "
                       "(3, 'a', DATE '2026-02-01'), (4, 'b', DATE '2026-01-01')) t(id, variant, day)")
    raw = copy.deepcopy(SURVEY)
    raw["experiments"] = {"wording": {"table": "shown", "entity": "id", "variant": "variant", "exposed": "day", "control": "b", "split": {"a": 0.5, "b": 0.5}, "cuped": 14}}
    got = Engine(build(raw), con=survey.con).run({"experiment": "wording", "measures": ["scored"], "as_of": AS_OF})
    rows = {r[0]: r[1:] for r in got.rows}
    assert rows["a"][got.columns.index("scored") - 1] == pytest.approx((15 + 2) / 2) and rows["b"][got.columns.index("scored") - 1] == pytest.approx(1.0)


def test_every_dialect_compiles_it():
    for name in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        e = Engine(build(SURVEY), dialect=name)
        assert e.compile({"measures": ["people", "mean_person", "answers@no_top1"], "by": ["given_band", "mean_band"], "as_of": AS_OF, "totals": True}).sql
        assert e.compile_features({"measures": ["scored"]}, dates=["2026-01-31", "2026-02-28"]).sql


def _without_a_life() -> dict:
    """The model of the drawn requests without its anchors, and without what cannot be loaded then."""
    raw = copy.deepcopy(RAW)
    for k in ("anchor", "anchors", "steps"):
        del raw["entity"][k]
    for k in ("controls", "saved", "experiments", "rollups", "samples"):
        raw.pop(k, None)
    for _ in range(100):
        try:
            build(raw)
            return raw
        except ModelError as e:
            what = re.match(r"(measure|dimension|modifier) (\w+)", str(e))
            assert what, e
            del raw[f"{what[1]}s"][what[2]]
    raise AssertionError("more than 100 entries read a life")


NO_LIFE = build(_without_a_life())
NO_LIFE_REF = with_roles(NO_LIFE)
OF_A_LIFE = re.compile(r"(cohort|life|stage|lifecycle)_")


def _known(ref: str, lives: bool) -> bool:
    """Whether the model without a life has the reference; `lives`: with a life window too, for the refusals."""
    if any(a in ref for a in ANCHORS) or not lives and (any(w in re.split(r"[@()]", ref) or f"@{w}" in ref or f"({w})" in ref for w in LIVES) or OF_A_LIFE.search(ref)):
        return False
    try:
        Resolver(NO_LIFE_REF).ref(ref)
    except (Refused, KeyError):
        return False
    return True


@st.composite
def lifeless_requests(draw):
    """The requests of the differential test on what is left of the model; one in six keeps a life window, a cohort or a step of life."""
    req, lives = draw(requests()), draw(st.integers(0, 5)) == 0
    for k in ("anchor", *(() if lives else ("cohort",))):
        req.pop(k, None)
    if not all(_known(r, lives) for r in re.findall(r"[a-z_]\w*@[\w@]+", req.get("formulas", {}).get("f1", ""))) or not lives and OF_A_LIFE.search(json.dumps(req["by"])):
        req = without_formula(req)
    has = lambda d: d in NO_LIFE.dimensions or d in PARTS or d in PERIODS or "__" in d or d.startswith("account_")
    req["by"] = [d for d in req["by"] if has(d) or d in NO_LIFE.calendar.units or d == "hour" or lives and OF_A_LIFE.match(d) and d[5:] not in ("bracket", "fortnight", "classic")]
    req["measures"] = list(dict.fromkeys(m for m in req["measures"] if m.split("@")[0] == "f1" or _known(m, lives))) or ["revenue", "buyers@no_whales"]
    for k in ("filters", "having"):
        kept = {n: c for n, c in req.pop(k, {}).items() if (all(has(d) for p in c for d in tree_dims(p)) if n in ("or", "and") else has(n) if k == "filters" else n in req["measures"])}
        if kept:
            req[k] = kept
    if not req["by"]:
        req.pop("totals", None)
        req.pop("fill", None)
    req.pop("subtotals", None)
    event("with a life" if lives else "without a life")
    return sort_kept(req)


@pytest.fixture(scope="module")
def data(dirty):  # noqa: F811  (the fixture imported above)
    return Data(NO_LIFE_REF, dirty)


@sharded(lifeless_requests)
def test_an_entity_without_an_anchor_agrees_with_reference(dirty, dirty_backend, data, req):  # noqa: F811
    event(compare(dirty, dirty_backend, data, req, models=(NO_LIFE, NO_LIFE_REF)))


def test_the_invariants_ask_no_life(survey):
    done = survey.invariants(request={"as_of": AS_OF})
    assert done.ok and done.outcomes, str(done)
