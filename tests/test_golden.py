"""Golden numbers (a control's `expect` as one number from outside, with its source) and the variants that explain a
miss; worked examples for an assistant (docs/design/difference.md, "Golden numbers"; docs/design/nearest.md)."""
from __future__ import annotations

import asyncio
import json

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, build

Q1 = ["2026-01-01", "2026-03-31"]


def _model(**controls) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["controls"] = controls
    return raw


def _revenue(con, where: str = "TRUE") -> float:
    return float(con.execute(f"SELECT sum(amount) FROM orders WHERE order_date BETWEEN DATE '{Q1[0]}' AND DATE '{Q1[1]}' AND ({where})").fetchone()[0])


def test_a_golden_number_met_and_missed(con):
    """A number from outside for a period: the revenue of the quarter without refunds, rounded to cents. Asked as
    `revenue@completed` it is met; asked as `revenue` it misses, and the variant that meets it is named (with @completed),
    the plain revenue being another number on these data; a number no variant gives names the nearest."""
    net, gross = _revenue(con, "status <> 'refunded'"), _revenue(con)
    assert abs(net - gross) > 1
    request = {"measures": ["revenue"], "period": Q1}
    engine = Engine(build(_model(
        met={"request": {**request, "measures": ["revenue@completed"]}, "expect": round(net, 2), "tolerance": 1e-6, "source": "Stripe export, Q1"},
        missed={"request": request, "expect": round(net, 2), "tolerance": 1e-6, "source": "Stripe export, Q1", "description": "What was revenue in Q1?"},
        nowhere={"request": request, "expect": round(gross * 1.37, 2), "tolerance": 1e-6})), con=con)
    got = {o.name: o for o in engine.reconcile().outcomes}
    assert got["met"].ok and not got["met"].explained
    assert not got["missed"].ok and got["missed"].problems[0].endswith(f"by hand ({round(net, 2)})")
    assert got["missed"].explained[0] == "source: Stripe export, Q1"
    assert "met by revenue@completed: with @completed" in got["missed"].explained
    assert not any("revenue@paid" in e for e in got["missed"].explained)
    (line,) = got["nowhere"].explained
    assert line.startswith("no variant of revenue meets it (9 tried") and "nearest: " in line
    assert "met by revenue@completed" in str(engine.reconcile())


def test_a_golden_number_by_month_is_explained_by_a_variant_too(con):
    """The rows of a breakdown from outside (completed revenue by month), against the plain revenue."""
    rows = con.execute(f"""SELECT CAST(date_trunc('month', order_date) AS DATE), round(sum(amount), 2) FROM orders
                           WHERE order_date BETWEEN DATE '{Q1[0]}' AND DATE '{Q1[1]}' AND status <> 'refunded' GROUP BY 1 ORDER BY 1""").fetchall()
    raw = yaml.safe_load(yaml.safe_dump(_model(m={"request": {"measures": ["revenue"], "by": ["month"], "period": Q1},
                                                  "expect": [list(r) for r in rows], "tolerance": 1e-6}), sort_keys=False))   # dates as dates, steps in order
    (o,) = Engine(build(raw), con=con).reconcile().outcomes
    assert not o.ok and o.explained == ("met by revenue@completed: with @completed",)


@pytest.mark.parametrize(("control", "why"), [
    ({"request": {"measures": ["revenue"], "by": ["month"]}, "expect": 12.5}, "expect is one number, so the request must answer one"),
    ({"request": {"measures": ["revenue", "orders"]}, "expect": 12.5}, "expect is one number"),
    ({"request": {"measures": ["revenue"]}, "expect": 12.5, "source": 3}, "source and description are texts"),
    ({"request": {"measures": ["revenue"]}, "expect": True}, "expect must be a list of rows"),
])
def test_a_golden_number_is_checked_when_the_model_is_loaded(control, why):
    with pytest.raises(ModelError, match=why):
        build(_model(x=control))


def test_worked_examples_are_the_controls_that_pass_and_the_saved_requests(con):
    """A control that passes is an example, with its question and how it was checked; one that differs is left out and
    counted; saved requests are examples (a feature table is not); `search` narrows by name, question or measure."""
    raw = _model(good={"request": {"measures": ["revenue"], "period": Q1}, "expect": round(_revenue(con), 2), "tolerance": 1e-6,
                       "source": "the board deck", "description": "Revenue of Q1?"},
                 bad={"request": {"measures": ["orders"], "period": Q1}, "expect": -1})
    engine = Engine(build(raw), con=con)
    found, notes = engine.examples()
    by = {e["name"]: e for e in found}
    assert by["good"] == {"name": "good", "kind": "control", "question": "Revenue of Q1?", "request": {"measures": ["revenue"], "period": Q1},
                          "checked": "its rows equal numbers from outside: the board deck"}
    assert "bad" not in by and notes == ["1 control(s) left out, their rows differ or their query failed on this database: bad"]
    saved = {n for n, s in engine.model.saved.items() if s.dates is None}
    assert saved and {e["name"] for e in found if e["kind"] == "saved"} == saved
    assert [e["name"] for e in engine.examples(search="q1")[0]] == ["good"]


def test_worked_examples_over_mcp(con):
    """The topic `examples` of the MCP tool `catalog` runs the controls once and serves the ones that pass, as requests."""
    pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.mcp_server import server
    raw = _model(good={"request": {"measures": ["revenue"], "period": Q1}, "expect": round(_revenue(con), 2), "tolerance": 1e-6, "description": "Revenue of Q1?"})
    runs = []
    engine = Engine(build(raw), con=con)
    reconcile = engine.reconcile
    engine.reconcile = lambda *a, **k: runs.append(1) or reconcile(*a, **k)

    async def run():
        async with Client(server(engine)) as c:
            return [await c.call_tool("catalog", {"topic": "examples", **s}) for s in ({}, {"search": "revenue"})]
    first, second = asyncio.run(run())
    data = first.structured_content or json.loads("".join(getattr(x, "text", "") for x in first.content))
    assert [e["name"] for e in data["examples"] if e["kind"] == "control"] == ["good"] and len(runs) == 1
    data = second.structured_content or json.loads("".join(getattr(x, "text", "") for x in second.content))
    assert data["examples"][0]["question"] == "Revenue of Q1?"
