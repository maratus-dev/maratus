"""Numbers that would be wrong with no note (the review of 16 Dec 2026): a division by 0, a filter value that matches
nothing, a repeated key in a dimension table, a share's note. Each is compared with SQL written by hand."""
from __future__ import annotations

from dataclasses import replace

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, build
from maratus.repeated import keyed

PAID = "count(*) FILTER (WHERE ca.channel = 'paid')"
BY_CHANNEL = "FROM orders o LEFT JOIN campaigns ca USING (campaign_id) GROUP BY 1 ORDER BY 1"


def test_a_division_by_zero_in_a_formula_of_the_request_is_empty(check):
    """`/` in a formula is DAX's DIVIDE: empty where the divisor is 0 or empty, on every database (DuckDB gave inf,
    PostgreSQL an error). In the row `paid` the divisor below is 0; in the others it is the orders."""
    check({"measures": ["per_other", "rest", "half"], "by": ["channel"],
           "formulas": {"per_other": "revenue / (orders - orders@paid)", "rest": "orders % (orders - orders@paid)", "half": "orders / 2"}},
          f"""SELECT ca.channel, sum(amount) / nullif(count(*) - {PAID}, 0), count(*) % nullif(count(*) - {PAID}, 0), count(*) / 2
              {BY_CHANNEL}""")


def test_a_division_by_zero_in_a_formula_of_the_model_is_empty(con, backend):
    """The model's own formulas divide the same way: a bare `/` is safe there too."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["per_other"] = {"expr": "revenue / (orders - orders@paid)"}
    engine = Engine(build(raw), dialect=backend.name)
    got = backend.query(engine.compile({"measures": ["per_other"], "by": ["channel"]}).sql)
    want = con.execute(f"SELECT ca.channel, sum(amount) / nullif(count(*) - {PAID}, 0) {BY_CHANNEL}").fetchall()
    assert [g[0] for g in got] == [w[0] for w in want]
    assert [g[1] for g in got] == pytest.approx([w[1] for w in want]), (got, want)
    assert any(w[1] is None for w in want) and any(w[1] is not None for w in want)      # the data has both


def test_a_filter_value_near_an_example_has_a_note(check):
    """`examples: [DE, FR, US]`: 'de' differs only by case, and is compared as written (no row: 0), with a note naming DE."""
    check({"measures": ["revenue"], "filters": {"country": ["de", "FR"]}},
          "SELECT sum(amount) FROM orders JOIN customers USING (customer_id) WHERE country IN ('de', 'FR')", notes=["FILTER_VALUE_NEAR"])
    check({"measures": ["revenue"], "filters": {"and": [{"country": " DE"}]}},
          "SELECT coalesce(sum(amount), 0) FROM orders JOIN customers USING (customer_id) WHERE country = ' DE'", notes=["FILTER_VALUE_NEAR"])
    check({"measures": ["revenue"], "filters": {"country": "DE"}},
          "SELECT sum(amount) FROM orders JOIN customers USING (customer_id) WHERE country = 'DE'")


def _with_values(**values):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for d, vs in values.items():
        raw["dimensions"][d]["values"] = vs
    return build(raw)


@pytest.mark.parametrize("request_, message, meant", [
    ({"filters": {"status": "Completed"}}, r"filters.status: 'Completed' is not one of its values \('completed', 'refunded'\)", "'completed'"),
    ({"filters": {"status": {"not": ["refund"]}}}, "filters.status: 'refund' is not one of its values", None),
    ({"filters": {"or": [{"status": "completed "}, {"country": "DE"}]}}, r"filters.or\[0\].status: 'completed ' is not one", "'completed'"),
])
def test_a_value_outside_a_closed_list_is_refused(request_, message, meant):
    """`values:` lists every value a dimension has: another value of a filter is refused, with the listed one that differs
    from it by case or spaces."""
    from maratus import QueryError
    engine = Engine(_with_values(status=["completed", "refunded"]))
    with pytest.raises(QueryError, match=message) as e:
        engine.compile({"measures": ["revenue"], **request_})
    assert e.value.code == "BAD_VALUE" and e.value.suggestion == meant
    engine.compile({"measures": ["revenue"], "filters": {"status": ["completed"], "and": [{"status": {"not": ["refunded"]}}]}})


@pytest.mark.parametrize("dimension, values, examples, message", [
    ("status", ["completed", True], None, "status: values: expected a list of values as written in the data"),
    ("status", "completed", None, "status: values: expected a list of values"),
    ("country", ["DE", "FR"], ["DE", "US"], r"country: the examples \['US'\] are not among its values \['DE', 'FR'\]"),
])
def test_values_of_a_dimension_are_checked_when_the_model_is_loaded(dimension, values, examples, message):
    from maratus import ModelError
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"][dimension]["values"] = values
    if examples is not None:
        raw["dimensions"][dimension]["examples"] = examples
    with pytest.raises(ModelError, match=message):
        build(raw)


def test_a_filter_that_matches_nothing_has_a_note(con, backend):
    """A filter none of whose values is in the data: the note says so, with the values the data writes case and spaces
    aside. The statement that looks (the answer's, with the probe) runs on every database. A value in no row has the
    note in an answer with rows too (probe.py, 16 Dec 2026): 'de' beside 'DE'."""
    from conftest import shop_engine
    engine = shop_engine(backend.name)
    for request, want in [
        ({"measures": ["revenue"], "filters": {"country": "de"}}, ["country: the filter value 'de' is in no row of the data", "writes it 'DE'"]),
        ({"measures": ["orders"], "by": ["month"], "filters": {"channel": ["payed", "Organic "]}},
         ["channel: the filter values 'payed', 'Organic ' are in no row", "writes it 'organic'"]),
        ({"measures": ["revenue"], "filters": {"and": [{"status": "complete"}]}}, ["status: the filter value 'complete' is in no row", "engine.values('status'"]),
        ({"measures": ["revenue"], "filters": {"country": "DE"}, "period": ["2020-01-01", "2020-01-31"]}, []),    # a value of the data: 0 is 0
        ({"measures": ["revenue"], "filters": {"country": ["de", "DE"]}, "period": ["2020-01-01", "2020-01-31"]},
         ["country: the filter value 'de' is in no row of the data", "writes it 'DE'"]),
    ]:
        compiled = engine.compile(request)
        assert compiled.probe is not None
        [(d, given)] = request["filters"].items()
        assert list(dict.fromkeys(v.dimension for v in compiled.probe.looked)) == [d if d != "and" else next(iter(given[0]))]
        _, got = compiled.probe.split(len(compiled.columns), backend.query(compiled.probe.sql))
        assert [n.code for n in got] == ["FILTER_MATCHED_NOTHING"] * bool(want), got
        assert all(w in str(got[0]) for w in want), got


def test_the_engine_looks_in_the_answers_own_statement(con):
    """Engine.run adds the note itself, from the one statement it sends (the answer with the probe), whatever the answer."""
    looked = []
    profile = Engine.from_file(MODEL, con=con).profile
    assert profile is not None
    engine = Engine.from_file(MODEL, con=con, profile=replace(profile, values=()))    # no values of country known: probed
    rows = engine._rows
    engine._rows = lambda sql, c=None, **kw: ("duckdb_tables()" in sql or looked.append(sql), rows(sql, c, **kw))[1]     # type: ignore[method-assign]          # the catalog aside (table_stamps.py)
    got = engine.run({"measures": ["revenue", "spend"], "filters": {"country": "de"}})
    assert [n.code for n in got.notes] == ["FILTER_VALUE_NEAR", "FILTER_MATCHED_NOTHING", "NO_LINK"], got.notes
    assert len([sql for sql in looked if "lower(trim(" in sql.lower()]) == 1
    looked.clear()
    got = engine.run({"measures": ["revenue"], "filters": {"country": "FR"}})
    assert not got.notes and len(looked) == 1 and got.rows[0][0] > 0


DUPLICATED = "SELECT * FROM campaigns UNION ALL SELECT * FROM campaigns WHERE campaign_id = (SELECT min(campaign_id) FROM campaigns)"


def test_a_repeated_key_of_a_joined_table_has_a_note(con, backend):
    """One campaign written twice: an order of it is counted twice wherever campaigns is joined (the rows as joined,
    as the hand-written query counts them), and the answer says so; an answer that does not join campaigns has no note.
    The statement that counts the repeats runs on every database."""
    from maratus.repeated import key_notes, repeated_keys
    con.execute(f"CREATE OR REPLACE TABLE dupk_campaigns AS {DUPLICATED}")
    tables = backend.load(["campaigns"], "dupk_")
    engine = Engine.from_file(MODEL, tables, dialect=backend.name)
    repeated = repeated_keys(engine.model, engine._rel, engine.dialect.finish, backend.query)
    assert {t: n for t, n in repeated.items() if n} == {"campaigns": 1, "acq_campaigns": 1}, repeated
    by_channel = engine.compile({"measures": ["revenue", "orders"], "by": ["channel"]})
    got = backend.query(by_channel.sql)
    want = con.execute("SELECT ca.channel, sum(amount), count(*) FROM orders LEFT JOIN dupk_campaigns ca USING (campaign_id) GROUP BY 1 ORDER BY 1").fetchall()
    assert [g[0] for g in got] == [w[0] for w in want] and [v for g in got for v in g[1:]] == pytest.approx([v for w in want for v in w[1:]])
    assert sum(g[2] for g in got) > con.execute("SELECT count(*) FROM orders").fetchone()[0]       # the data tells the two apart
    assert [n.code for n in key_notes(engine.model, by_channel.joins, repeated)] == ["KEY_REPEATED"]
    assert "campaigns: 1 row repeats a value of its key campaign_id" in key_notes(engine.model, by_channel.joins, repeated)[0]
    plain = engine.compile({"measures": ["revenue"], "by": ["country"]})
    assert plain.joins == ("customers",) and key_notes(engine.model, plain.joins, repeated) == []


def _sent(monkeypatch):
    """The statements every engine sends from now on, its key check at creation too."""
    sent: list[str] = []
    rows = Engine._rows
    monkeypatch.setattr(Engine, "_rows", lambda self, sql, c=None, quiet=False: (sent.append(sql), rows(self, sql, c, quiet))[1])
    return sent


def test_the_engine_reads_the_keys_once_when_it_is_made(con, monkeypatch):
    """An engine made with a connection reads its profile then, in one statement, and keeps it as it keeps its model:
    two answers that join campaigns say the key repeats, and no answer sends the check again. check_keys=False reads
    nothing, and an answer that joins a keyed table says the keys were not checked."""
    con.execute(f"CREATE OR REPLACE TABLE dupk_campaigns AS {DUPLICATED}")
    sent = _sent(monkeypatch)
    engine = Engine.from_file(MODEL, {"campaigns": "dupk_campaigns"}, con=con)
    read = len([sql for sql in sent if "count(DISTINCT" in sql and "WHERE 1 = 0" not in sql])          # not what binds.py asks, which reads no row
    assert read == len({engine._rel(t) for t, _ in keyed(engine.model)}), sent       # each table once, for all its roles
    assert engine.profile is not None and dict(engine.profile.keys or ())["campaigns"] == 1
    for _ in range(2):
        got = engine.run({"measures": ["revenue"], "by": ["channel"]})
        assert [n.code for n in got.notes] == ["KEY_READ_ONCE"], got.notes
    assert len([sql for sql in sent if "count(DISTINCT" in sql and "WHERE 1 = 0" not in sql]) == read, sent   # two runs on one engine: never again
    assert not engine.run({"measures": ["revenue"]}).notes          # joins nothing
    off = Engine.from_file(MODEL, {"campaigns": "dupk_campaigns"}, con=con, check_keys=False)
    assert off.profile is None and len([sql for sql in sent if "count(DISTINCT" in sql and "WHERE 1 = 0" not in sql]) == read
    got = off.run({"measures": ["revenue"], "by": ["channel"]}).notes
    assert [n.code for n in got] == ["KEYS_NOT_CHECKED"] and "(check_keys=False)" in got[0]
    assert not off.run({"measures": ["revenue"]}).notes


def test_a_profile_is_a_value_given_to_another_engine(con, monkeypatch):
    """A server reads the profile once and gives it to every engine it makes: those read no rows (the catalog only, to
    see that it is the data the profile read), and their answers say what it says; an engine made without a connection and run on one has no profile, and says so."""
    con.execute(f"CREATE OR REPLACE TABLE dupk_campaigns AS {DUPLICATED}")
    tables = {"campaigns": "dupk_campaigns"}
    profile = Engine.from_file(MODEL, tables, check_keys=False).read_profile(con)
    assert dict(profile.keys or ())["campaigns"] == 1 and profile.repeats() == dict(profile.keys or ())
    sent = _sent(monkeypatch)
    given = Engine.from_file(MODEL, tables, con=con, profile=profile)
    assert given.profile is profile, [u for u in given.profile.unchecked if u not in profile.unchecked]
    assert sent and all("duckdb_" in sql or "current_database()" in sql for sql in sent), sent
    assert [n.code for n in given.run({"measures": ["revenue"], "by": ["channel"]}).notes] == ["KEY_READ_ONCE"]
    assert [n.code for n in Engine.from_file(MODEL, tables, profile=profile).run({"measures": ["revenue"], "by": ["channel"]}, con).notes] == ["KEY_READ_ONCE"]
    assert not [sql for sql in sent if "count(DISTINCT" in sql], sent
    bare = Engine.from_file(MODEL, tables).run({"measures": ["revenue"], "by": ["channel"]}, con).notes
    assert [n.code for n in bare] == ["KEYS_NOT_CHECKED"] and "made without a connection" in bare[0]


def test_the_dirty_data_has_a_key_written_twice():
    """The differential test's dirty data writes agency 3 twice: no campaign has it, so no row is multiplied and every
    number is the one with the key once; an answer that joins agencies (in either role) says the key repeats, one that
    does not join them says nothing."""
    import duckdb
    from conftest import DATA
    from test_differential import DIRT
    con = duckdb.connect()
    con.execute(DATA)
    con.execute(DIRT)
    engine = Engine.from_file(MODEL, con=con)
    for by, table in [("agency", "agencies"), ("acq_agency", "acq_agencies")]:
        got = engine.run({"measures": ["orders"], "by": [by]})
        # and the orders of a campaign (a customer) the table does not hold (orphans.py): in the empty group of the agency too
        assert [n.code for n in got.notes] == ["KEY_READ_ONCE", "ORPHAN_ROWS"], got.notes
        assert str(got.notes[0]).startswith(f"{table}: 1 row repeats"), got.notes
    got = engine.run({"measures": ["revenue", "orders"], "by": ["agency"]})
    want = con.execute("""SELECT a.agency, sum(o.amount), count(*) FROM orders o LEFT JOIN campaigns ca USING (campaign_id)
                          LEFT JOIN (SELECT DISTINCT * FROM agencies) a USING (agency_id) GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert [r[0] for r in got.rows] == [w[0] for w in want] and [v for r in got.rows for v in r[1:]] == pytest.approx([v for w in want for v in w[1:]])
    assert [n.code for n in engine.run({"measures": ["orders"], "by": ["channel"]}).notes] == ["ORPHAN_ROWS"]


def test_a_filter_that_keeps_every_row_is_a_property_of_a_request(con):
    """properties.py: the request with `{"not": [a value no row has]}` in place of a filter answers what it does without
    the filter, every measure. A campaign written twice breaks it: the filter on channel joins campaigns, the request
    without it does not; but for an engine that knows the key repeats, which reads the campaign once."""
    from maratus.properties import properties
    con.execute(f"CREATE OR REPLACE TABLE dupk_campaigns AS {DUPLICATED}")
    request = {"measures": ["revenue", "aov", "buyers"], "by": ["month"], "filters": {"channel": ["paid"]}}
    for tables, checked, ok in [({}, True, True), ({"campaigns": "dupk_campaigns"}, False, False), ({"campaigns": "dupk_campaigns"}, True, True)]:
        engine = Engine.from_file(MODEL, tables, con=con, check_keys=checked)
        report = properties(engine.model, engine.compile, engine._rows, request, only="keeping every row")
        assert [o.name for o in report.outcomes] == ["filter on channel keeping every row = none"]
        assert report.ok == ok, report.outcomes
        assert ok or any(p.startswith("revenue: row (") for p in report.outcomes[0].problems)


@pytest.mark.parametrize("measure, mixed", [
    ("revenue@share(D7)", True),                 # revenue@D7 / revenue: the note the formula has
    ("revenue@paid@share(D7)", True),            # revenue@paid@D7 / revenue@paid
    ("revenue@D7@share(paid)", False),           # revenue@D7@paid / revenue@D7: one life window
    ("week_share", True),                       # a derived measure of the model that mixes them
    ("week_share@D7", False),                   # ... with the window on the whole
    ("f", True),                                # a formula of the request, as before
])
def test_life_mixed_comes_from_the_instances(measure, mixed):
    """LIFE_MIXED says that the sides of a measure count different cohorts: decided by the instances it reads, not by
    where the text that mixes them was written (until 16 Dec 2026 a formula of the request only)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["week_share"] = {"expr": "revenue@D7 / revenue"}
    got = Engine(build(raw)).compile({"measures": [measure], "formulas": {"f": "revenue@D7 / nullif(revenue, 0)"}, "as_of": "2026-05-09"})
    assert [n.code for n in got.notes].count("LIFE_MIXED") == int(mixed), got.notes


OLD_ENOUGH = [("revenue@D1", {}, False),                                       # every cohort by as_of has lived one day
              ("revenue@D7", {"cohort": ["2026-01-01", "2026-05-03"]}, False),    # the last cohort lived D7 on 9 May
              ("revenue@D7", {"cohort": ["2026-01-01", "2026-05-04"]}, True),     # one day more: a cohort not old enough may be there
              ("revenue@D7", {"cohort": ["2026-01-01", "2026-03-01"], "anchor": "signup"}, False)]


@pytest.mark.parametrize("measure,extra,mixed", OLD_ENOUGH)
def test_life_mixed_is_not_said_where_no_cohort_is_too_young(measure, extra, mixed):
    got = Engine.from_file(MODEL).compile({"measures": ["f"], "formulas": {"f": f"{measure} / nullif(revenue, 0)"}, "as_of": "2026-05-09", **extra})
    assert ("LIFE_MIXED" in [n.code for n in got.notes]) == mixed, got.notes


def test_life_mixed_stays_for_a_fact_whose_data_may_end_before_as_of():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["watermark"] = "max(order_date)"
    got = Engine(build(raw)).compile({"measures": ["f"], "formulas": {"f": "revenue@D1 / nullif(revenue, 0)"}, "as_of": "2026-05-09"})
    assert "LIFE_MIXED" in [n.code for n in got.notes], got.notes


def test_life_mixed_under_each_speaks_of_events():
    """Lives that start at each event: the young ones are events, not cohorts."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["seen"] = {"fact": "events", "agg": "count"}
    f = {"f": "seen@each(tickets_opened)@life(0, 6) / nullif(seen@each(tickets_opened)@life(-1, -1), 0)"}
    got = Engine(build(raw)).compile({"measures": ["f"], "formulas": f, "as_of": "2026-05-09"})
    text = next(n for n in got.notes if n.code == "LIFE_MIXED")
    assert "only the events that have lived 7 days" in text and "cohort" not in text, text
