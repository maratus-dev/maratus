"""The data profile's checks of the data's sanity and of the database (22 Dec 2026): intervals that end before they start or
overlap, rows repeated whole, column types against the model's use, a collation that ignores case, today by the
database's clock, orphans the answer's statement does not count, the notes of columnar answers and of materialize, and
the command `profile` with its file and what it reads again. Every count is checked against a query written by hand over
the raw tables."""
from __future__ import annotations

import json
import warnings
from dataclasses import replace

import duckdb
import pytest

from maratus import Engine, NotesWarning, load_profile, save_profile
from maratus.__main__ import main
from maratus.data_notes import data_notes, family, type_notes
from maratus.model import load

MODEL = """
name: sanity
tables:
  people: {key: person_id}
  plans: {key: plan}
entity: {table: people, key: person_id, anchor: joined}
facts:
  subs: {table: subs, from: started, to: ended, entity: person_id, joins: {plans: plan}}
  sales: {table: sales, date: day, entity: person_id, joins: {plans: plan}}
dimensions:
  plan_name: {table: plans, expr: name}
  region: {table: people, expr: region}
measures:
  price: {fact: subs, agg: sum, expr: price, read: closing}
  open_subs: {fact: subs, agg: count, read: closing}
  revenue: {fact: sales, agg: sum, expr: amount}
  sold: {fact: sales, agg: count}
saved:
  by_plan: {request: {measures: [revenue], by: [plan_name], as_of: 2026-03-31}, as: view}
"""

DATA = """
CREATE TABLE people(person_id INTEGER, joined DATE, region VARCHAR);
INSERT INTO people VALUES (1, DATE '2026-01-01', 'North'), (2, DATE '2026-01-02', 'South'), (3, DATE '2026-01-03', 'north');
CREATE TABLE plans(plan VARCHAR, name VARCHAR);
INSERT INTO plans VALUES ('a', 'Basic'), ('b', 'Pro');
CREATE TABLE subs(person_id INTEGER, plan VARCHAR, price INTEGER, started DATE, ended DATE);
INSERT INTO subs VALUES
  (1, 'a', 10, DATE '2026-01-01', DATE '2026-02-01'),
  (1, 'b', 20, DATE '2026-01-15', NULL),                  -- overlaps the row above
  (2, 'a', 10, DATE '2026-02-10', DATE '2026-02-05'),     -- ends before it starts
  (2, 'a', 10, DATE '2026-03-01', NULL),
  (3, 'zz', 5, DATE '2026-01-05', NULL);                  -- a plan the table does not hold
CREATE TABLE sales(person_id INTEGER, plan VARCHAR, amount INTEGER, day DATE);
INSERT INTO sales VALUES (1, 'a', 10, DATE '2026-03-01'), (1, 'a', 10, DATE '2026-03-01'), (2, 'zz', 7, DATE '2026-03-02'),
  (3, 'b', 4, DATE '2026-03-03');
"""


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute(DATA)
    return c


@pytest.fixture
def model(tmp_path):
    path = tmp_path / "model.yaml"
    path.write_text(MODEL, encoding="utf-8")
    return load(path)


def _codes(result):
    return [n.code for n in result.notes]


def _one(con, sql):
    return con.execute(sql).fetchone()[0]


def test_intervals_that_end_early_or_overlap_are_noted(con, model):
    """The profile's counts are the hand-written ones, and an answer that reads the fact says them; one that does not is silent."""
    engine = Engine(model, con=con)
    ended = _one(con, "SELECT count(*) FROM subs WHERE ended < started")
    over = _one(con, """SELECT count(*) FROM subs b WHERE (b.ended IS NULL OR b.ended > b.started) AND EXISTS (SELECT 1 FROM subs a
        WHERE a.person_id = b.person_id AND a.started < b.started AND (a.ended IS NULL OR a.ended > b.started))""")
    assert ended == 1 and over >= 1
    p = engine.profile
    assert p is not None and dict(p.intervals) == {"subs": ended} and dict(p.overlaps) == {"subs": over}
    got = engine.run({"measures": ["price"], "as_of": "2026-03-31"})
    assert "INTERVALS_ENDED_EARLY" in _codes(got) and "INTERVALS_OVERLAP" in _codes(got)
    assert f"{over:,} row" in next(n for n in got.notes if n.code == "INTERVALS_OVERLAP")
    counted = engine.run({"measures": ["open_subs"], "as_of": "2026-03-31"})         # a count of rows held: overlaps are no error there
    assert "INTERVALS_OVERLAP" not in _codes(counted) and "INTERVALS_ENDED_EARLY" in _codes(counted)
    other = engine.run({"measures": ["revenue"], "as_of": "2026-03-31"})
    assert not [c for c in _codes(other) if c.startswith("INTERVALS")]


def test_column_types_against_the_models_use(tmp_path, model):
    """A date kept as text, a join key of another family and a date of instants not declared zoned are each noted."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("ALTER TABLE sales ALTER day TYPE VARCHAR")
    c.execute("ALTER TABLE subs ALTER started TYPE TIMESTAMPTZ")
    engine = Engine(model, con=c)
    assert engine.profile is not None
    said = [str(n) for n in type_notes(model, engine.profile, ["sales"])]     # DuckDB refuses the answer itself: VARCHAR against DATE
    assert len(said) == 1 and said[0].startswith("sales.day, the date of sales, is VARCHAR")
    said = [str(n) for n in engine.run({"measures": ["price"], "as_of": "2026-03-31"}).notes if n.code == "COLUMN_TYPE"]
    assert len(said) == 1 and "holds instants" in said[0] and "zoned" in said[0]


@pytest.mark.parametrize(("type_", "want"), [("Nullable(String)", "text"), ("VARCHAR2", "text"), ("timestamp with time zone", "zoned"),
                                             ("datetimeoffset", "zoned"), ("DateTime64(3)", "date"), ("NUMBER", "number"), ("bit", "boolean")])
def test_the_families_of_types(type_, want):
    assert family(type_) == want


def test_a_collation_that_ignores_case_is_noted(model):
    c = duckdb.connect()
    c.execute("SET default_collation = 'nocase'")
    c.execute(DATA)
    engine = Engine(model, con=c)
    got = engine.run({"measures": ["revenue"], "by": ["region"], "as_of": "2026-03-31"})
    assert [n for n in got.notes if n.code == "CASE_IGNORED" and str(n).startswith("region:")]
    assert "CASE_IGNORED" not in _codes(engine.run({"measures": ["revenue"], "by": ["month"], "as_of": "2026-03-31"}))


def test_the_databases_today_differing_from_the_engines(con, model):
    """A profile that read another current date than the engine's: the note, only without `as_of`."""
    p = Engine(model, con=con).profile
    assert p is not None and p.server.days_ahead == 0 and p.server.zone
    moved = Engine(model, con=con, profile=replace(p, server=replace(p.server, days_ahead=1)))
    assert "SERVER_DATE" in _codes(moved.run({"measures": ["revenue"]}))
    assert "SERVER_DATE" not in _codes(moved.run({"measures": ["revenue"], "as_of": "2026-03-31"}))


def test_orphans_the_statement_does_not_count(con, model):
    """A request with a totals row does not count orphans in its statement: the profile's count over all history is told."""
    engine = Engine(model, con=con)
    n = _one(con, "SELECT count(*) FROM sales s WHERE s.plan NOT IN (SELECT plan FROM plans)")
    assert n == 1
    req = {"measures": ["revenue"], "by": ["plan_name"], "totals": True, "as_of": "2026-03-31"}
    assert engine.compile(req).uncounted and not (engine.compile(req).probe and engine.compile(req).probe.orphans)
    said = [str(x) for x in engine.run(req).notes if x.code == "ORPHANS_IN_DATA"]
    assert len(said) == 1 and said[0].startswith(f"sales: {n} row of all its history has a plan that finds no row of plans")
    plain = engine.run({"measures": ["revenue"], "by": ["plan_name"], "as_of": "2026-03-31"})
    assert "ORPHAN_ROWS" in _codes(plain) and "ORPHANS_IN_DATA" not in _codes(plain)
    unread = Engine(model, con=con, profile_seconds=0).run(req)
    assert "ORPHANS_NOT_COUNTED" in _codes(unread) and "ORPHANS_IN_DATA" not in _codes(unread)


def test_every_way_of_asking_says_the_orphans(con, model):
    engine = Engine(model, con=con)
    assert "ORPHANS_IN_DATA" in _codes(engine.mix_rate({"measures": ["revenue"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-31"},
                                                        "plan_name", volume="sold"))


def test_columnar_answers_carry_the_notes(con, model):
    """df in attrs, arrow in the schema's metadata, polars and numpy as a warning; the rows are those of `run`."""
    engine = Engine(model, con=con)
    req = {"measures": ["revenue"], "by": ["plan_name"], "as_of": "2026-03-31", "filters": {"region": ["North", "Nowhere"]}}
    ran = engine.run(req)
    codes = _codes(ran)
    assert "FILTER_MATCHED_NOTHING" in codes
    df = engine.df(req)
    assert list(df.columns) == list(ran.columns) and len(df) == len(ran.rows)
    assert [n["code"] for n in df.attrs["maratus"]["notes"]] == codes
    assert ran.df().attrs["maratus"]["notes"] == df.attrs["maratus"]["notes"]
    pytest.importorskip("pyarrow")
    table = engine.arrow(req)
    assert table.column_names == list(ran.columns) and table.num_rows == len(ran.rows)
    meta = json.loads(table.schema.metadata[b"maratus"])
    assert [n["code"] for n in meta["notes"]] == codes
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        out = engine.numpy(req)
    assert list(out) == list(ran.columns) and len(out["revenue"]) == len(ran.rows)
    assert [w for w in seen if w.category is NotesWarning and "FILTER_MATCHED_NOTHING" in str(w.message)]


def test_an_empty_columnar_answer(con, model):
    """An answer without rows: an empty frame with the answer's columns, not the probe's one row."""
    engine = Engine(model, con=con)
    df = engine.df({"measures": ["revenue"], "by": ["plan_name"], "as_of": "2026-03-31", "filters": {"region": ["Nowhere"]}})
    assert list(df.columns) == ["plan_name", "revenue"] and len(df) == 0


def test_materialized_views_keep_the_profile_notes(con, model):
    engine = Engine(model, con=con)
    lines = engine.materialize()
    assert [x for x in lines if "1 row of all its history has a plan that finds no row of plans" in x], lines
    comment = _one(con, "SELECT comment FROM duckdb_views() WHERE view_name = 'by_plan'")
    assert "finds no row of plans" in comment


def test_the_profile_command_and_what_it_reads_again(tmp_path, monkeypatch, capsys):
    """`profile` writes every check, rows repeated whole too; a second run reads again only the tables that changed."""
    db, out = tmp_path / "s.duckdb", tmp_path / "profile.json"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)
    model = tmp_path / "model.yaml"
    model.write_text(MODEL, encoding="utf-8")
    sent: list[str] = []
    rows = Engine._rows
    monkeypatch.setattr(Engine, "_rows", lambda self, sql, c=None, quiet=False: (sent.append(sql), rows(self, sql, c, quiet))[1])
    assert main(["profile", str(model), str(db), "--out", str(out)]) == 0
    p = load_profile(out)
    with duckdb.connect(str(db), read_only=True) as c:
        twice = _one(c, "SELECT count(*) - (SELECT count(*) FROM (SELECT DISTINCT * FROM sales)) FROM sales")
    assert twice == 1 and dict(p.repeated) == {"sales": 1, "subs": 0} and p.done and p.budget is None and not p.unchecked
    assert "sales: 1 rows repeat another row whole" in capsys.readouterr().out
    first = len(sent)
    sent.clear()
    assert main(["profile", str(model), str(db), "--out", str(out)]) == 0
    again = load_profile(out)
    assert (again.repeated, again.orphans, again.keys, again.facts) == (p.repeated, p.orphans, p.keys, p.facts)
    assert len(sent) < first and not [s for s in sent if "DISTINCT *" in s]
    with duckdb.connect(str(db)) as c:
        c.execute("INSERT INTO sales SELECT * FROM sales WHERE person_id = 3")
    sent.clear()
    assert main(["profile", str(model), str(db), "--out", str(out)]) == 0
    assert dict(load_profile(out).repeated) == {"sales": 2, "subs": 0}
    repeats = [s for s in sent if "DISTINCT *" in s]
    assert len(repeats) == 1 and "sales" in repeats[0]                    # subs did not change: its checks are taken
    with duckdb.connect(str(db), read_only=True) as c:
        engine = Engine(load(model), con=c, profile=load_profile(out))
        assert "ROWS_REPEATED" in _codes(engine.run({"measures": ["revenue"], "as_of": "2026-03-31"}))


def test_a_profile_file_round_trips(con, model, tmp_path):
    p = Engine(model, con=con).read_profile(full=True)
    save_profile(p, tmp_path / "p.json")
    assert load_profile(tmp_path / "p.json") == p
    (tmp_path / "bad.json").write_text('{"version": 99}', encoding="utf-8")
    with pytest.raises(ValueError, match="command `profile`"):
        load_profile(tmp_path / "bad.json")


USES = MODEL.replace("dimensions:\n", "dimensions:\n  amount_value: {table: people, expr: person_id}\n").replace("measures:\n", """modifiers:
  north: {filters: {region: North}}
  in_north: {where: "{region} = 'North'"}
  no_top: {trim: {measure: north_revenue, drop_largest: 1}}
funnels:
  journey: {fact: sales, per: entity, within: 30 days, steps: {came: "{region} = 'North'", again: "amount > 0"}}
measures:
  north_revenue: {fact: sales, agg: sum, expr: amount, where: "{region} = 'North'"}
  lower_sales: {fact: sales, agg: sum, expr: amount, where: "plan = 'a'"}
  lower_count: {fact: sales, agg: count, where: "plan = 'a'"}
""")

NORTH = {"region": "North"}


@pytest.fixture
def uses(tmp_path):
    path = tmp_path / "uses.yaml"
    path.write_text(USES, encoding="utf-8")
    c = duckdb.connect()
    c.execute("SET default_collation = 'nocase'")
    c.execute(DATA)
    return Engine(load(path), con=c)


@pytest.mark.parametrize("request_", [
    {"measures": ["revenue"], "by": ["region"]},
    {"measures": ["revenue"], "filters": NORTH},
    {"measures": ["revenue"], "filters": {"and": [NORTH]}},
    {"measures": ["revenue"], "filters": {"or": [NORTH, {"plan_name": "Pro"}]}},
    {"measures": ["revenue@north"]},
    {"measures": ["revenue@in_north"]},
    {"measures": ["north_revenue"]},
    {"measures": ["share"], "formulas": {"share": "north_revenue / revenue"}},
    {"measures": ["mine"], "define": {"mine": {"of": "revenue", "filters": NORTH}}},
    {"measures": ["revenue@no_top"]},
    {"measures": ["journey.came"]},
], ids=["by", "filters", "and", "or", "modifier-filter", "modifier-where", "measure-where", "formulas", "define", "trim-ranking", "funnel-step"])
def test_a_collation_that_ignores_case_is_noted_however_the_column_is_compared(uses, request_):
    got = uses.run({**request_, "as_of": "2026-03-31"})
    assert [n for n in got.notes if n.code == "CASE_IGNORED" and "region" in str(n)]


@pytest.mark.parametrize("request_", [
    {"measures": ["revenue"]},
    {"measures": ["revenue@ignore(region)"], "filters": NORTH},
    {"measures": ["revenue@ignore(region)"], "filters": {"and": [NORTH]}},
    {"measures": ["revenue"], "filters": {"amount_value": 1}},
], ids=["not-read", "ignored-filter", "ignored-where", "numeric"])
def test_no_case_note_where_no_text_is_compared(uses, request_):
    assert "CASE_IGNORED" not in _codes(uses.run({**request_, "as_of": "2026-03-31"}))


@pytest.mark.parametrize("measure", ["lower_sales", "revenue@each(lower_count)@life(-7, -1)"])
def test_a_text_column_of_a_condition_is_noted(uses, measure):
    """A column a condition names itself (not through a dimension) is compared without its case too, in the condition of
    the events a window is counted around as well."""
    said = [str(n) for n in uses.run({"measures": [measure], "as_of": "2026-03-31"}).notes if n.code == "CASE_IGNORED"]
    assert said and "sales.plan" in said[0]


@pytest.mark.parametrize("request_", [
    {"measures": ["revenue"], "filters": {"region": 5}},
    {"measures": ["revenue"], "filters": {"and": [{"region": {"gt": 5}}]}},
], ids=["filters", "and"])
def test_a_text_column_compared_with_a_number_is_noted(uses, request_):
    c = uses.compile({**request_, "as_of": "2026-03-31"})
    assert uses.profile is not None
    said = [str(n) for n in data_notes(uses.model, uses.profile, c, True) if n.code == "COLUMN_TYPE"]
    assert said and "people.region" in said[0]
