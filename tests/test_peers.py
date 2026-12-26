"""An entity beside those most like it by a number (`peers`, docs/design/peers.md): counted by hand on nine schools."""
from __future__ import annotations

import duckdb
import jsonschema
import pytest

from maratus import Engine, ModelError, QueryError, build
from maratus.catalog import request_schema

# need: dee 8, ann 10, hal 11, bob 12, cat 14, eve 30 (elementary), fay 11 (a middle school), gus unknown. hal has no test this year;
# ida (14, as cat) tested 30 pupils, too few to be anybody's peer.
SCHOOLS = """
CREATE TABLE schools (id VARCHAR, kind VARCHAR, need INTEGER);
INSERT INTO schools VALUES ('ann', 'E', 10), ('bob', 'E', 12), ('cat', 'E', 14), ('dee', 'E', 8), ('eve', 'E', 30), ('fay', 'M', 11), ('gus', 'E', NULL), ('hal', 'E', 11), ('ida', 'E', 14);
CREATE TABLE tests (school VARCHAR, day DATE, tested INTEGER, passed INTEGER);
INSERT INTO tests VALUES ('ann', '2026-04-01', 100, 50), ('bob', '2026-04-01', 60, 40), ('bob', '2026-04-02', 40, 20), ('cat', '2026-04-01', 200, 80),
    ('dee', '2026-04-01', 50, 10), ('eve', '2026-04-01', 100, 90), ('fay', '2026-04-01', 100, 100), ('gus', '2026-04-01', 100, 5), ('hal', '2025-04-01', 100, 100), ('ida', '2026-04-01', 30, 30);
"""
MODEL = {
    "name": "schools",
    "tables": {"schools": {"key": "id"}},
    "entity": {"table": "schools", "key": "id"},
    "facts": {"tests": {"table": "tests", "date": "day", "entity": "school"}, "schools": {"table": "schools", "entity": "id"}},
    "dimensions": {"school": {"table": "schools", "expr": "id"}, "kind": {"table": "schools"}, "need": {"table": "schools"}, "day_of_test": {"table": "tests", "expr": "day"},
                   "is_middle": {"expr": "CASE WHEN {kind} = 'M' THEN 1 ELSE 0 END"}},
    "measures": {"tested": {"fact": "tests", "agg": "sum", "expr": "tested"}, "passed": {"fact": "tests", "agg": "sum", "expr": "passed"},
                 "rate": {"expr": "passed / tested"}, "schools": {"fact": "schools", "agg": "count"}},
}
YEAR = ["2026-01-01", "2026-12-31"]
NEAREST = {"alike_in": "need", "nearest": 1, "same": ["kind"], "among": {"took": {"gt": 49}}}


def of_peers(measure: str, agg: str, **peers) -> dict:
    return {"measure": measure, "period": YEAR, "agg": agg, "peers": {**NEAREST, **peers}}


@pytest.fixture(scope="module")
def schools():
    con = duckdb.connect()
    con.execute(SCHOOLS)
    engine = Engine(build(MODEL), con=con)

    def ask(define: dict, **more) -> dict:
        shown = {f"x_{n}": {"of": n, "fact": "schools", "agg": "max"} for n in define}
        got = engine.run({"measures": list(shown), "by": ["school"], "as_of": "2026-12-31", "define": {"took": {"measure": "tested", "period": YEAR}, **define, **shown}, **more})
        return {r[0]: r[1] if len(r) == 2 else tuple(r[1:]) for r in got.rows}
    ask.engine = engine
    return ask


def test_the_nearest_with_ties_pooled_and_averaged(schools):
    """ann (10): bob (12) and dee (8) are both 2 away, so both are her one nearest: pooled 70 of 150, averaged (0.6 + 0.2) / 2 = 0.4. The plausible wrong
    ones: 0.6 (bob, cut by the key), 0.5 (ann herself, 0 away), 1.0 (fay, 1 away, another kind), hal, 1 away, who took no test. eve is far from everybody and has
    cat all the same; fay has nobody of her kind; hal and ida have peers without being one, and nobody has ida, though she is as near as cat; the need of gus is not known."""
    got = schools({"p": of_peers("passed", "sum"), "n": of_peers("tested", "sum"), "mean": of_peers("rate", "avg"), "k": of_peers("rate", "count")})
    assert got == {"ann": (70, 150, pytest.approx(0.4), 2), "bob": (130, 300, pytest.approx(0.45), 2), "cat": (60, 100, pytest.approx(0.6), 1), "dee": (50, 100, pytest.approx(0.5), 1),
                   "eve": (80, 200, pytest.approx(0.4), 1), "fay": (None,) * 4, "gus": (None,) * 4, "hal": (110, 200, pytest.approx(0.55), 2), "ida": (80, 200, pytest.approx(0.4), 1)}


def test_within_a_distance_and_a_peer_without_rows(schools):
    """At most 2 away: eve has nobody; both limits: hal has four, dee and cat tied for the third place. Without `among` hal is ann's nearest and has no value
    this year, so she has a peer and no number."""
    assert schools({"k": {**of_peers("tested", "count"), "peers": {"alike_in": "need", "within": 2, "same": "kind"}}}) == {
        "ann": 2, "bob": 3, "cat": 2, "dee": 1, "eve": None, "fay": None, "gus": None, "hal": 2, "ida": 2}
    assert schools({"k": of_peers("tested", "count", nearest=3, within=4)}) == {"ann": 3, "bob": 3, "cat": 2, "dee": 2, "eve": None, "fay": None, "gus": None, "hal": 4, "ida": 3}
    alone = {"alike_in": "need", "nearest": 1, "same": ["is_middle"]}
    assert schools({"v": {**of_peers("tested", "sum"), "peers": alone}, "k": {**of_peers("tested", "count"), "peers": alone}})["ann"] == (None, 0)


def test_the_requests_filters_choose_no_peers(schools):
    """Asked of ann alone, her peers are those of the whole list; a filter on the peers' value keeps schools by it."""
    p = {"p": of_peers("passed", "sum")}
    assert schools(p, filters={"school": ["ann"]}) == {"ann": 70}
    assert set(schools(p, filters={"p": {"gt": 75}})) == {"bob", "eve", "hal", "ida"}


def test_the_note_the_schema_and_the_draft(schools):
    request = {"measures": ["schools"], "by": ["p"], "as_of": "2026-12-31", "define": {"took": {"measure": "tested", "period": YEAR}, "p": of_peers("passed", "sum", within=5)}}
    engine = schools.engine
    codes = {n.code: str(n) for n in engine.compile(request).notes}
    assert "p: sum of passed over the 1 others nearest in need, at most 5 away, with the same kind, with took > 49; every one as near" in codes["PEERS"] and "UNUSED_NAME" not in codes
    assert not list(jsonschema.Draft202012Validator(request_schema(engine.model)).iter_errors(request))
    draft = engine.define_yaml(request)
    assert '"peers": ' not in draft and 'peers: {"alike_in": "need", "nearest": 1, "within": 5, "same": ["kind"], "among": {"took": {"gt": 49}}}, agg: sum' in draft
    for name in ("postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        assert "DENSE_RANK()" in Engine(build(MODEL), dialect=name).sql(request).upper(), name


def test_what_it_refuses():
    def refused(match, peers, **more):
        with pytest.raises(ModelError, match=match):
            build({**MODEL, "dimensions": {**MODEL["dimensions"], "g": {"measure": "passed", "agg": "sum", "peers": peers, **more}}})
    refused("give nearest", {"alike_in": "need"})
    refused("unknown key closest", {"alike_in": "need", "closest": 3})
    refused("nearest is a number of entities", {"alike_in": "need", "nearest": 0})
    refused("within is the largest distance", {"alike_in": "need", "within": -1})
    refused("peers need agg", {"alike_in": "need", "nearest": 3}, agg=None)
    refused("bins beside peers", {"alike_in": "need", "nearest": 3}, bins=[0, 1])
    refused("day_of_test is not a value of the entity", {"alike_in": "need", "nearest": 3, "same": ["day_of_test"]})
    refused("unknown dimension nobody", {"alike_in": "nobody", "nearest": 3})
    refused("ranks among a part of the entities itself", {"alike_in": "g", "nearest": 3})
    with pytest.raises(ModelError, match="agg puts together the values of `peers`"):
        build({**MODEL, "dimensions": {"g": {"measure": "passed", "agg": "sum"}}})
    with pytest.raises(QueryError, match="define.g.peers: the entities whose values"):
        Engine(build(MODEL)).compile({"measures": ["g"], "define": {"g": {"of": "passed", "peers": NEAREST}}})
