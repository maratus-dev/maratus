"""Several entities of one model (docs/design/entities.md; SEMANTICS section 2): organisations and their users. A request picks whose
cohorts, life windows, trims and values per entity it counts; the rest of the model is as it was."""
from __future__ import annotations

import copy
import datetime as dt
import json

import duckdb
import jsonschema
import pytest
from hypothesis import HealthCheck, event, example, given, settings
from reference import Data, Evaluator, with_roles
from reference_cells import Evaluator as Cells
from reference_cells import NotCovered
from test_differential import DIFF_MODEL, EXAMPLES, RAW, requests

from maratus import Engine, ModelError, QueryError, build
from maratus.catalog import catalog, markdown, request_schema
from maratus.extend import apply_map
from maratus.osi.untrusted import clean_model
from maratus.profile_file import load_profile, save_profile

AS_OF = "2026-03-31"
JAN, FEB, MAR = dt.date(2026, 1, 1), dt.date(2026, 2, 1), dt.date(2026, 3, 1)
# Organisation 1 (users 10, 11) signed on 5 January, 2 (users 12, 13) on 10 February. User 12 of organisation 2 has a row in organisation 1; one row
# is of nobody (a job), one of a user the table does not hold. Each amount is a power of two: a sum tells its rows.
TABLES = """
CREATE TABLE organizations AS SELECT * FROM (VALUES (1, DATE '2026-01-05', 'big'), (2, DATE '2026-02-10', 'small')) t(id, signed, size);
CREATE TABLE users AS SELECT * FROM (VALUES (10, 1, DATE '2026-01-05', 'de'), (11, 1, DATE '2026-02-03', 'fr'), (12, 2, DATE '2026-02-10', 'de'),
  (13, 2, DATE '2026-03-02', 'fr')) t(id, org_id, joined, country);
CREATE TABLE events AS SELECT * FROM (VALUES
  (1, 10, DATE '2026-01-05', 1), (1, 10, DATE '2026-02-20', 2), (1, 11, DATE '2026-02-03', 4), (1, 11, DATE '2026-02-21', 8), (2, 12, DATE '2026-02-10', 16),
  (2, NULL, DATE '2026-02-12', 32), (2, 13, DATE '2026-03-02', 64), (2, 99, DATE '2026-03-03', 128), (1, 12, DATE '2026-03-05', 256)) t(org_id, user_id, day, amount);
CREATE TABLE invoices AS SELECT * FROM (VALUES (1, DATE '2026-02-01', 100), (2, DATE '2026-03-01', 50)) t(org_id, day, amount)"""
SAAS = {
    "name": "saas",
    "entity": {"table": "organizations", "key": "id", "anchor": "signed"},
    "entities": {"users": {"table": "users", "key": "id", "anchor": "joined", "joins": {"organizations": "org_id"}, "steps": {"life_fortnight": 14}}},
    "facts": {"events": {"date": "day", "entity": "org_id", "entities": {"users": "user_id"}, "previous": {"before": "amount"}},
              "signups": {"table": "users", "date": "joined", "entity": "org_id", "entities": {"users": "id"}},
              "invoices": {"date": "day", "entity": "org_id"}},
    "dimensions": {"size": {"table": "organizations", "expr": "size"}, "country": {"table": "users", "expr": "country"},
                   "events_each": {"measure": "actions"}, "paid_band": {"measure": "billed", "bins": [0, 100]}},
    "measures": {"actions": {"fact": "events", "agg": "count"}, "amount": {"fact": "events", "agg": "sum", "expr": "amount"},
                 "active_users": {"fact": "events", "agg": "count_distinct", "expr": "user_id"}, "before_amount": {"fact": "events", "agg": "sum", "expr": "before"},
                 "new_users": {"fact": "signups", "agg": "count"}, "billed": {"fact": "invoices", "agg": "sum", "expr": "amount"},
                 "median_amount": {"agg": "median", "of": "amount", "per": "entity"}, "median_billed": {"agg": "median", "of": "billed", "per": "entity"},
                 "twice": {"expr": "median_billed * 2"}},
    "modifiers": {"no_top1": {"trim": {"measure": "amount", "drop_largest": 1}}, "no_payer": {"trim": {"measure": "billed", "drop_largest": 1}}},
}
# the model of the users alone, written by hand: what a request that picks them reads
USERS = {**{k: v for k, v in SAAS.items() if k != "entities"},
         "tables": {"organizations": {"key": "id"}},
         "entity": {"table": "users", "key": "id", "anchor": "joined", "steps": {"life_fortnight": 14}},
         "facts": {"events": {"date": "day", "entity": "user_id", "joins": {"organizations": "org_id"}, "previous": {"before": "amount"}, "previous_per": "org_id"},
                   "signups": {"table": "users", "date": "joined", "entity": "id", "joins": {"organizations": "org_id"}},
                   "invoices": {"date": "day", "joins": {"organizations": "org_id"}}},
         "dimensions": {k: v for k, v in SAAS["dimensions"].items() if k != "paid_band"},
         "measures": {k: v for k, v in SAAS["measures"].items() if k not in ("median_billed", "twice")},
         "modifiers": {"no_top1": SAAS["modifiers"]["no_top1"]}}
ASKED = [{"measures": ["active_users", "new_users", "amount", "amount@D7"], "by": ["cohort_month"], "totals": True}, {"measures": ["active_users"], "by": ["cohort_month", "life_month"]},
         {"measures": ["median_amount", "amount@no_top1"]}, {"measures": ["actions", "amount@D30"], "by": ["size"]}, {"measures": ["amount"], "by": ["month", "stage_month"]},
         {"measures": ["new_users", "actions"], "by": ["events_each"]}, {"measures": ["amount", "billed"], "by": ["cohort_month"], "cohort": ["2026-02-01", "2026-02-28"]},
         {"measures": ["f"], "by": ["country"], "formulas": {"f": "amount@DAY0 / nullif(new_users, 0)"}}, {"measures": ["median_amount@D7"], "by": ["month"]}]


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(TABLES)
    yield con
    con.close()


@pytest.fixture(scope="module")
def saas(con):
    return Engine(build(SAAS), con=con)


def rows(engine, **req):
    return [tuple(r) for r in engine.run({"as_of": AS_OF, **req}).rows]


def codes(engine, **req):
    return {n.code: str(n) for n in engine.run({"as_of": AS_OF, **req}).notes}


def test_the_cohorts_of_users_and_of_organisations(saas):
    """By hand. Users who joined in January: 10, with 1 + 2; in February 11 and 12, with 4 + 8 and 16 + 256, 4 + 16 of it in their first seven days. The
    organisations' cohorts put user 12's row of organisation 1 in January and nobody's 32 and user 99's 128 in February: 3 active users over 2 new ones."""
    asked = {"measures": ["active_users", "new_users", "amount", "amount@D7"], "by": ["cohort_month"]}
    assert rows(saas, **asked, entity="users") == [(JAN, 1, 1, 3, 1), (FEB, 2, 2, 284, 20), (MAR, 1, 1, 64, 64)]
    assert rows(saas, **asked) == rows(saas, **asked, entity="organizations") == [(JAN, 3, 2, 271, 1), (FEB, 3, 2, 240, 48)]


def test_what_is_per_entity_follows_the_picked_one(saas):
    """By hand. Per user 3, 12, 272, 64 and 128 (user 99), a median of 64; without the largest, 511 - 272. Per organisation 271 and 240."""
    asked = {"measures": ["median_amount", "amount@no_top1", "amount"]}
    assert rows(saas, **asked) == [(255.5, 240, 511)] and rows(saas, **asked, entity="users") == [(64, 239, 511)]
    assert rows(saas, measures=["new_users"], by=["events_each"], entity="users") == [(1, 1), (2, 3)]
    assert rows(saas, measures=["new_users"], by=["events_each"]) == [(4, 2), (5, 2)]
    assert "OTHER_ENTITY" not in codes(saas, **asked) and "OTHER_ENTITY" not in codes(saas, measures=["amount"], by=["month"], entity="users")
    said = codes(saas, **asked, entity="users")["OTHER_ENTITY"]
    assert "median_amount" in said and "no_top1" in said and "organizations" in said
    assert codes(saas, measures=["new_users"], by=["events_each"], entity="users")["OTHER_ENTITY"].startswith("events_each: ")


def test_a_row_is_joined_to_each_entity_by_its_own_column(saas):
    """The organisation of an event is the event's: user 12's 256 is of the big one, whichever entity is picked (through the user: 15 and 336). A
    row's previous value is the previous of its organisation: 1 + 4 + 2 + 8 and 16 + 32 + 64 (along the users: 1 + 4 + 16)."""
    for entity in ("organizations", "users"):
        assert rows(saas, measures=["amount"], by=["size"], entity=entity) == [("big", 271), ("small", 240)]
        assert rows(saas, measures=["before_amount"], entity=entity) == [(127,)]
        assert rows(saas, measures=["amount"], by=["country"], entity=entity) == [("de", 275), ("fr", 76), (None, 160)]


def test_rows_of_nobody_are_said(saas, con, tmp_path):
    said = codes(saas, measures=["amount"], by=["cohort_month"], entity="users")["ROWS_WITHOUT_ENTITY"]
    assert "1 row has no user_id" in said and "1 row has a user_id that users does not hold" in said
    assert "ROWS_WITHOUT_ENTITY" not in codes(saas, measures=["amount"], by=["cohort_month"])
    save_profile(saas.profile, tmp_path / "p.json")
    kept = Engine(saas.model, con=con, profile=load_profile(tmp_path / "p.json"))
    assert codes(kept, measures=["amount"], by=["cohort_month"], entity="users")["ROWS_WITHOUT_ENTITY"] == said
    unread = Engine(saas.model, con=con, profile_seconds=0)
    assert "PROFILE_NOT_CHECKED" in codes(unread, measures=["amount"], by=["cohort_month"], entity="users")


def test_a_fact_that_names_no_picked_entity_is_said(saas):
    """The invoices are of organisations: by the users' cohorts they are read by their own month, as spend is, and the note says so."""
    asked = {"measures": ["billed"], "by": ["cohort_month"]}
    assert rows(saas, **asked) == [(JAN, 100), (FEB, 50)] and rows(saas, **asked, entity="users") == [(FEB, 100), (MAR, 50)]
    assert codes(saas, **asked, entity="users")["OTHER_ENTITY"].startswith("invoices: no column names users")
    assert "OTHER_ENTITY" not in codes(saas, measures=["billed"], by=["month"], entity="users")


@pytest.mark.parametrize("request_, says", [
    ({"measures": ["median_billed"]}, "median_billed: not in a request whose entity is users: per entity, but invoices has no entity"),
    ({"measures": ["f"], "formulas": {"f": "twice + 1"}}, "twice: .*it reads median_billed"),
    ({"measures": ["amount@no_payer"]}, "no_payer: not in a request"),
    ({"measures": ["amount"], "filters": {"paid_band": 0}}, "paid_band: not in a request"),
    ({"measures": ["amount"], "entity": "teams"}, "entity: expected one of organizations, users"),
], ids=["nested", "through a formula", "trim", "dimension", "unknown"])
def test_what_the_picked_entity_cannot_have_is_refused(saas, request_, says):
    for zone in ({}, {"timezone": "America/New_York"}):
        with pytest.raises(QueryError, match=says):
            saas.compile({"as_of": AS_OF, "entity": "users", **zone, **request_})
    if "entity" not in request_:
        assert saas.compile({"as_of": AS_OF, **request_}).sql


def test_the_model_refuses_what_it_cannot_tell():
    def says(text, change):
        raw = copy.deepcopy(SAAS)
        change(raw)
        with pytest.raises(ModelError, match=text):
            build(raw)
    says("a role of it", lambda m: m["facts"]["events"].update(joins={"users": "org_id"}))
    says("none of the model's `entities`", lambda m: m["facts"]["events"].update(entities={"teams": "user_id"}))
    says("the model's `entity`: write its column in `entity`", lambda m: m["facts"]["events"].update(entities={"organizations": "org_id"}))
    says("the model declares one entity", lambda m: m.pop("entities"))
    says("entities: the entities beside `entity`", lambda m: m.pop("entity"))
    says("one table holds one entity", lambda m: m["entities"].update(people={"table": "users", "key": "id"}))
    says("is not the key of users", lambda m: m.update(tables={"users": {"key": "user_no"}}))
    says("entities: users: steps without `anchor`", lambda m: m["entities"]["users"].pop("anchor"))
    # a table that names no organisation reaches it through its user and through its project: which one is meant is not said
    def two_ways(m):
        m["tables"] = {"organizations": {"key": "id"}, "projects": {"key": "id", "joins": {"organizations": "org_id"}}}
        m["facts"]["messages"] = {"date": "day", "entities": {"users": "user_id"}, "joins": {"projects": "project_id"}}
    says("organizations is reached both", two_ways)


def test_the_same_as_the_model_of_the_users_alone(saas, con):
    """A request that picks the users has the rows of the model written for them alone; and both reference evaluators' rows."""
    alone, model, covered = Engine(build(USERS), con=con), with_roles(build(SAAS)), 0
    data = Data(model, con)
    assert rows(alone, measures=["before_amount"], by=["cohort_month"]) == rows(saas, measures=["before_amount"], by=["cohort_month"], entity="users")
    for asked in ASKED:
        req = {"as_of": AS_OF, "by": [], **asked}
        assert rows(saas, **req, entity="users") == rows(alone, **req), asked
        for picked in ({}, {"entity": "users"}):
            got = sorted(rows(saas, **req, **picked), key=str)
            want = [Evaluator(model, con, data).answer({**req, **picked})]
            try:
                want.append(Cells(model, con).answer({**req, **picked}))
                covered += 1
            except NotCovered:
                pass
            for w in want:
                assert [tuple(None if v is None else float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in r) for r in got] == \
                    [tuple(None if v is None else pytest.approx(float(v)) if not isinstance(v, (str, dt.date, bool)) else v for v in r) for r in sorted(map(tuple, w), key=str)], (asked, picked)
    assert covered >= 6


def _shop_of_two() -> dict:
    """The shop of the differential test with its customers as one of `entities`, beside another (a role of their table)."""
    raw = {k: v for k, v in copy.deepcopy(RAW).items() if k not in ("experiments", "rollups", "samples", "saved", "controls")}
    raw["tables"]["people"] = {"table": "customers", "key": "customer_id"}
    raw["entities"] = {"buyers": raw["entity"]}
    raw["entity"] = {k: v for k, v in raw["entity"].items() if k != "joins"} | {"table": "people"}
    for f in raw["facts"].values():
        if "entity" in f:
            f["entities"] = {"buyers": f["entity"]}
    return raw


SHOP, OF_TWO = Engine(DIFF_MODEL), Engine(build(_shop_of_two()))


def _told(engine, req):
    try:
        c = engine.compile(req)
    except QueryError as e:
        return str(e)
    # a note names whose life it speaks of: `customers` of the shop are `buyers` beside another entity
    return c.sql, c.columns, [str(n).replace("the life of buyers,", "the life of customers,").replace(": buyers whose ", ": customers whose ") for n in c.notes if n.code != "OTHER_ENTITY"]


@settings(max_examples=min(EXAMPLES, 300), deadline=None, suppress_health_check=list(HealthCheck), database=None)
@example({"measures": ["revenue@D3"], "by": ["status"], "as_of": "2026-05-02"})
@example({"measures": ["cash@life(1, 3)@shift(1, retail_week)@total"], "by": [], "as_of": "2026-04-10", "period": ["2026-01-29", "2026-04-12"]})
@given(requests())
def test_a_picked_entity_is_asked_as_the_only_one(req):
    """Any request of the shop has the statement and the notes of the shop with one entity, whose rows the differential test checks."""
    want = _told(SHOP, req)
    event("refused" if isinstance(want, str) else "compiled")
    assert _told(OF_TWO, {**req, "entity": "buyers"}) == want


def test_every_way_of_asking_reads_the_picked_entity(saas):
    asked = {"measures": ["amount"], "as_of": AS_OF, "entity": "users"}
    assert saas.run({**asked, "by": ["month"]}).dates["entity"] == "users"
    behind = saas.rows({**asked, "by": ["cohort_month"]}, {"cohort_month": MAR})
    assert [(r["user_id"], r["amount"]) for r in behind.dicts()] == [(13, 64)]
    table = saas.features({"measures": ["amount"], "entity": "users"}, dates=[AS_OF])
    assert sorted(r[-2:] for r in table.rows if r[-2] is not None) == [(10, 3), (11, 12), (12, 272), (13, 64)]
    low, high = saas.run({**asked, "intervals": 0.95}).rows[0][1:]
    assert (low, high) != saas.run({**asked, "entity": "organizations", "intervals": 0.95}).rows[0][1:]
    with pytest.raises(QueryError, match="differ in `entity`"):
        saas.difference({**asked, "period": ["2026-02-01", "2026-02-28"]}, {**asked, "entity": "organizations", "period": ["2026-03-01", "2026-03-31"]})
    top = saas.change_by({**asked, "period": ["2026-03-01", "2026-03-31"], "measures": ["median_amount"]}, "country")
    assert [r["median_amount"] for r in top.dicts() if r["is_total"]] == [128]          # of users 13, 99 and 12; of the organisations 224
    done = saas.invariants(request={"as_of": AS_OF, "entity": "users"}, only="cohort")
    assert done.ok and done.outcomes, str(done)


def test_saved_and_defined_requests_of_another_entity(con):
    raw = {**SAAS, "saved": {"user_cohorts": {"request": {"measures": ["active_users"], "by": ["cohort_month"], "entity": "users"}, "as": "view"}}}
    assert "users" in build(raw).saved["user_cohorts"].request["entity"]
    with pytest.raises(ModelError, match="median_billed: not in a request"):
        build({**raw, "saved": {"x": {"request": {"measures": ["median_billed"], "entity": "users"}, "as": "view"}}})
    asked = {"measures": ["mine"], "define": {"mine": {"of": "amount", "agg": "max", "per": "entity"}}, "as_of": AS_OF}
    e = Engine(build(SAAS), con=con)
    assert rows(e, **asked) == [(271,)] and rows(e, **asked, entity="users") == [(272,)]


def test_the_catalog_and_the_schema_name_the_entities(saas):
    cat = catalog(saas.model)
    assert [(e["name"], e["default"], e["facts"]) for e in cat["entities"]] == [("organizations", True, ["events", "signups", "invoices"]), ("users", False, ["events", "signups"])]
    assert cat["entities"][1]["left_out"] == ["median_billed", "no_payer", "paid_band", "twice"] and "life_fortnight" in cat["calendar"]
    assert "## Entities" in markdown(saas.model)
    check = jsonschema.Draft202012Validator(request_schema(saas.model))
    assert check.is_valid({"measures": ["amount"], "by": ["life_fortnight"], "entity": "users"}) and not check.is_valid({"measures": ["amount"], "entity": "teams"})
    assert "entities" not in catalog(DIFF_MODEL) and "entity" not in request_schema(DIFF_MODEL)["properties"]


def test_a_mapped_and_an_untrusted_model_keep_their_entities():
    mapped, _ = apply_map(copy.deepcopy(SAAS), {"users": "people", "users.id": "person_id", "users.joined": "since", "events.user_id": "who"})
    assert mapped["entities"]["users"] == {"table": "people", "key": "person_id", "anchor": "since", "joins": {"organizations": "org_id"}, "steps": {"life_fortnight": 14}}
    assert mapped["facts"]["events"]["entities"] == {"users": "who"} and build(mapped).entities["users"].facts["events"].entity == "who"
    raw = copy.deepcopy(SAAS)
    raw["entities"]["users"]["axes"] = {"account": {"since": "read_text('/etc/passwd')"}, "fine": {"since": "joined"}}
    read, notes = clean_model(json.loads(json.dumps(raw)))
    assert list(read["entities"]["users"]["axes"]) == ["fine"] and any("entities.users.axes.account" in n for n in notes)


def test_every_dialect_compiles_it():
    for name in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        assert Engine(build(SAAS), dialect=name).compile({**ASKED[0], "measures": ["active_users", "amount@D7", "median_amount", "amount@no_top1"], "entity": "users", "as_of": AS_OF}).sql
