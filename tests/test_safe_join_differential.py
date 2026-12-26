"""The requests of the differential test over tables whose keys repeat (SEMANTICS section 1): the engine, told so by the data, against the reference, which
makes the one row of each key itself (tests/reference/one_row.py). A copy that is the same in every column, one that differs in the columns requests
break down by, a customer with two anchors, an agency two tables away; the orders of all of them are in the data, so a reading of any of these tables
that is not one row per key gives another number."""
from __future__ import annotations

import duckdb
import pytest
from conftest import DATA
from hypothesis import event
from reference.data import Data
from test_differential import DIFF_MODEL, DIRT, REF_MODEL, case, compare, requests, sharded

from maratus.one_row import with_repeats

COPIES = """
INSERT INTO campaigns SELECT * FROM campaigns WHERE campaign_id IN (2, 5);
INSERT INTO campaigns SELECT campaign_id, CASE WHEN channel = 'paid' THEN 'organic' ELSE 'paid' END, agency_id FROM campaigns WHERE campaign_id = 4;
INSERT INTO agencies VALUES (1, 'Another');
INSERT INTO customers SELECT * FROM customers WHERE customer_id % 7 = 0;
INSERT INTO customers SELECT * REPLACE ('IT' AS country) FROM (SELECT DISTINCT * FROM customers WHERE customer_id % 10 = 3);
INSERT INTO customers SELECT * REPLACE (first_order_date + 9 AS first_order_date) FROM (SELECT DISTINCT * FROM customers WHERE customer_id % 11 = 5);
"""
FOUND = dict.fromkeys(("campaigns", "acq_campaigns", "agencies", "acq_agencies", "customers"), 1)
MODEL, REF = (with_repeats(m, FOUND, (), "duckdb") for m in (DIFF_MODEL, REF_MODEL))


@pytest.fixture(scope="module")
def dirty():
    c = duckdb.connect()
    for sql in (DATA, DIRT, COPIES):
        c.execute(sql)
    yield c
    c.close()


@pytest.fixture(scope="module")
def dirty_backend(dirty):
    from conftest import Backend
    return Backend("duckdb", dirty), {}


@pytest.fixture(scope="module")
def data(dirty):
    return Data(REF, dirty)


@sharded(requests)
@case({"measures": ["revenue", "orders", "aov"], "by": ["channel", "country"], "as_of": "2026-03-31", "totals": True})
@case({"measures": ["revenue@D30", "new_customers", "revenue@no_whales"], "by": ["cohort_month", "acq_channel"], "as_of": "2026-04-05"})
@case({"measures": ["new_customers", "arpu@D7"], "by": ["month"], "as_of": "2026-04-05", "filters": {"country": ["DE", "IT"]}})
@case({"measures": ["avg_aov", "median_aov@no_top1"], "by": ["country", "month"], "as_of": "2026-04-05"})
@case({"measures": ["revenue"], "by": ["agency", "acq_agency"], "as_of": "2026-04-05"})
def test_requests_over_repeated_keys_agree(dirty, dirty_backend, data, req):
    event(compare(dirty, dirty_backend, data, req, (MODEL, REF)))
