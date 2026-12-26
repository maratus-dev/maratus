"""A long number in a product: DuckDB multiplied two decimals in 18 digits and overflowed."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine
from maratus.decimals import widened
from maratus.model import build

Z = 1.6448536269514722
AS_OF = "2026-05-09"


@pytest.mark.parametrize("text, want", [
    ("100.0 * 1.6448536269514722 * amount", "100.0e0 * 1.6448536269514722e0 * amount"),
    ("amount * (1234.5678 * -9876.54321)", "amount * (1234.5678e0 * -9876.54321e0)"),
    ("1.6448536269514722 * 1000", "1.6448536269514722e0 * 1000"),
    ("0.21 * 1.2 * amount + 100", "0.21 * 1.2 * amount + 100"),                       # short numbers stay as written
    ("amount * 2 + 1.6448536269514722", "amount * 2 + 1.6448536269514722"),           # a sum does not overflow
    ("note = '2.0 * 1.6448536269514722' AND x * 1.5e3 > 0", "note = '2.0 * 1.6448536269514722' AND x * 1.5e3 > 0"),
])
def test_only_the_long_factors_of_a_product_are_written_as_doubles(text, want):
    assert widened(text) == want


def test_long_factors_in_the_models_texts_and_in_a_request(con):
    """In a measure's expr and where, a dimension's expr and a request's formula."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["dear"] = {"table": "orders", "expr": f"amount > 100.0 * {Z} / 3"}
    raw["measures"]["scaled"] = {"fact": "orders", "agg": "sum", "expr": f"100.0 * {Z} * amount",
                                 "where": f"amount * 1000 * {Z} > 0 and {{dear}}"}
    q = {"measures": ["scaled", "f"], "formulas": {"f": f"100.0 * {Z} * orders"}, "as_of": AS_OF}
    got = con.execute(Engine(build(raw)).compile(q).sql).fetchone()
    want = con.execute(f"""SELECT sum(100e0 * {Z}e0 * amount) FILTER (WHERE amount > 100e0 * {Z}e0 / 3), 100e0 * {Z}e0 * count(*)
                           FROM orders WHERE order_date <= '{AS_OF}'""").fetchone()
    assert got == pytest.approx(want)
