"""Feature tables over a spine (features_spine.py) against the reference evaluator: requests of the differential test
read per the entity (a dimension of the customer's key added to its model) or per one plain dimension (a product, a
country, a plan, a category through a bridge), each key of a spine as of the day before its date. The reference answers
the request with every fact cut at that day (`until`) and evaluates it on the spine's keys too (they are rows of the
answer): a key without rows has each measure as the reference computes it there (0 for sums and counts, the formula over
those, a window what it reads), emptied where
the engine's rule says (SEMANTICS section 13): per the entity, in every row, the entity before its anchor or younger
than a life window (the reference's lives_by and known_under), an entity its own conditions or a trim leave out (the
reference's left_out; a trim ranks every entity together, `entity_rows`); in a key without rows, a measure the note
SPINE names, `"fill": false`."""
from __future__ import annotations

import copy
import datetime as dt
import warnings

import pytest
from backends import TooManyStages
from hypothesis import reject
from hypothesis import strategies as st
from reference import Data, Evaluator, Refused, as_date, lives_by, with_roles
from test_differential import (  # noqa: F401  (fixtures used by the tests below)
    RAW,
    case,
    dirty,
    dirty_backend,
    feature_requests,
    mixes_units,
    order,
    same,
    sharded,
)

from maratus import Engine, ModelError, QueryError, build

SPINE_RAW = copy.deepcopy(RAW)
SPINE_RAW["dimensions"]["customer_id"] = {"table": "customers", "expr": "customer_id"}    # the entity's key, for the reference
SPINE_MODEL = build(SPINE_RAW)
SPINE_REF = with_roles(SPINE_MODEL)
KEYS = ["product", "product_name", "country", "channel", "plan", "status", "category", "currency"]   # plain dimensions of a table
SPINE = "__spine"           # the drawn request's spine keys, taken out before it is asked


@st.composite
def spine_requests(draw):
    """A feature request with the key of its spine (`by`: absent, the entity's, or a plain dimension) and keys: some the
    data has, one it does not; per the entity, no request filter (the engine leaves an entity they leave out
    empty, which the reference does not compute for a request's own conditions: test_features_spine.py has it by hand)."""
    req = draw(feature_requests())
    req.pop("having", None)             # refused over a spine (a row per pair), as a merge of small groups is
    req.pop("min_group", None)
    key = draw(st.sampled_from([None, None, "customer_id", *KEYS]))
    if key is None or key == "customer_id":
        req.pop("filters", None)
        req["by"] = [key] if key else []
        req[SPINE] = sorted(set(draw(st.lists(st.integers(1, 410), min_size=1, max_size=12))) | {9001})
    else:
        req["by"] = [key]
        req[SPINE] = [*draw(st.lists(st.sampled_from(HELD[key]), min_size=1, max_size=4, unique=True)), "no such value" if isinstance(HELD[key][0], str) else 999]
    if not req["by"]:
        del req["by"]
    return req


HELD = {"product": [1, 2, 3, 4], "product_name": ["Lamp", "Kite", "Atlas", "Mug", "Puzzle"], "country": ["DE", "FR", "US", "de", "Ål"],
        "channel": ["paid", "organic"], "plan": ["basic", "pro", "legacy"], "status": ["completed", "refunded"], "category": ["toys", "gifts"],
        "currency": ["EUR", "GBP", "USD"]}


@pytest.fixture(scope="module")
def data(dirty):  # noqa: F811  (the fixture imported above)
    return Data(SPINE_REF, dirty)


class SpineEvaluator(Evaluator):
    """The reference over the spine's keys as well as the keys its instances have rows for; per the entity, an instance
    empty for an entity its own conditions or its trim leave out, in every row (as in an inner answer by entity)."""
    spine_keys: frozenset = frozenset()
    entity = False

    def keys_of(self, nodes):
        self.found = super().keys_of(nodes)
        return self.found | {(k,) for k in self.spine_keys}

    def evaluate(self, node, keys):
        out = super().evaluate(node, keys)
        if self.entity and node[0] == "inst":
            drop = self.left_out(node[1])
            out = [None if k[0] in drop or k[0] in self.window_outliers(node[1], k) else v for k, v in zip(keys, out)]
        return out


@case({"measures": ["tz_cart.carted", "purchase_conversion", "customer_days", "tz_viewers@no_top50"], "as_of": "2026-04-12",   # an outlier
       "period": "last 7 days", "__spine": [29, 137, 162, 174, 256, 340, 347, 384, 9001]})                            # without views: empty
# a `period` that starts after as_of: nothing of it is known, so a measure of whole months moved into it (`parallel`)
# is empty as every other is; it showed the largest order of the days moved up to as_of, 6772 (16 Dec 2026)
@case({"measures": ["max_order@big_spender@parallel(-1, month)"], "by": ["channel"], "period": ["2026-03-26", "2026-04-28"], "as_of": "2026-03-18",
       "__spine": ["paid", "no such value"]})
# the spine's keys are rows of the day's answer: a measure that gives values without making rows (a window over dates)
# has its own value for a key the others have no row of; it was its value over no rows, 0 (16 Dec 2026)
@case({"measures": ["tips@to_date(year)", "orders@paid"], "by": ["channel"], "period": ["2026-01-14", "2026-05-12"], "as_of": "2026-03-01",
       "__spine": ["paid", "organic", "no such value"]})
@case({"measures": ["median_category@lapsed@total(lifecycle_week)@repeat_d7", "tips@to_date(year)@repeat_d7@completed", "f1@two_paid"], "by": ["channel"],
       "as_of": "2026-03-01", "period": ["2026-01-14", "2026-05-12"], "cohort": "this quarter",
       "filters": {"account_week": {"lt": 0}, "account_day": {"not": [0], "empty": False}},
       "formulas": {"f1": "fortnight_country@life(4, 4)@vip / nullif(earned_week@to_date(fiscal_year)@total(acq_channel), 0)"},
       "__spine": ["paid", "organic", "no such value"]})
# per the entity: a ratio of two windows for a customer without rows of the period (it was empty)
@case({"measures": ["viewers@last(7, day)@core@D7", "avg_subscriptions@top_country_out@was_big@period_busy", "f1@big"], "as_of": "2026-05-05",
       "period": ["2026-02-21", "2026-03-28"],
       "formulas": {"f1": "median_status@to_date(fiscal_year) / nullif(max_order@to_date(fiscal_year)@ignore(country)@big, 0)"}, "guards": False,
       "__spine": [36, 63, 64, 75, 224, 247, 260, 312, 333, 344, 9001]})
# ... and one window of a year to date, next to measures of the last month, for a customer without rows of that month
# (third drawn case of the integration run: empty, the reference 55.49)
@case({"measures": ["max_channel_spend@spender_big@known_no_whales@anchor(signup)", "usd_each@to_date(fiscal_year)", "customer_days@share(usd_big)",
                    "week_share@no_top50@shift(-2, day)@share(D3)"], "as_of": "2026-03-14", "period": "last month", "guards": False,
       "__spine": [1, 359, 377, 9001]})
# shift(n, period) per the entity: whether the customer has a value yet read the measure without the request's `period`
# and refused it (a drawn case, 17 Dec 2026)
# a customer's row holds the customer's own values whatever measures stand beside (review of 20 Dec 2026): too young for a
# life window, outside a filter on its own dimension, a trim's outlier ranked among every customer of the day, a cap
@case({"measures": ["orders@D7", "orders", "revenue@de", "revenue@no_top1"], "as_of": "2026-02-27", "__spine": [11, 18, 1, 9001]})
@case({"measures": ["revenue@no_whales", "revenue@capped", "revenue@no_top1@last(30, day)", "signed_up"], "anchor": "signup", "as_of": "2026-03-20",
       "__spine": [1, 2, 7, 178, 9001]})
@case({"measures": ["revenue", "tz_events@shift(-1, period)@big_spender@DAY0", "f1"], "as_of": "2026-04-12", "period": ["2026-01-01", "2026-04-14"],
       "timezone": "Asia/Kolkata", "formulas": {"f1": "any_buy.hours - any_buy.bought"}, "__spine": [1, 9001]})
# a `period` after as_of: a key without rows is empty as every row of the answer is, not 0 (the as_of rule, by the day's statement)
@case({"measures": ["tips_day@last(1, quarter)@shift(-1, fiscal_quarter)@before(2026-02-15)", "max_order@big_spender@parallel(-1, month)", "orders_d30_each",
                    "daily_revenue"], "by": ["channel"], "as_of": "2026-03-18", "period": ["2026-03-26", "2026-04-28"],
       "filters": {"signup_d7": {"in": [1, 0]}}, "__spine": ["paid", "no such value"]})
# a customer whose life begins the day after as_of (92) is none yet, whatever is counted of it (a drawn case, 24 Dec 2026: this file's _lived took one day too many)
@case({"measures": ["ticket_midnights@ignore(country)", "max_order@before(2026-02-15)", "order_spread@shift(1, retail_year)", "calendar_days@share(country, month)"],
       "as_of": "2026-03-16", "__spine": [2, 4, 92, 145, 162, 251, 256, 282, 381, 9001]})
@sharded(spine_requests)
def test_a_spine_agrees_with_reference(dirty, dirty_backend, data, req):  # noqa: F811  (the fixtures imported above)
    req = dict(req)
    keys = req.pop(SPINE)
    as_of = dt.date.fromisoformat(req.pop("as_of"))
    day = as_of + dt.timedelta(days=1)
    by = req.get("by", ["customer_id"])
    b, tables = dirty_backend
    try:
        f = Engine(SPINE_MODEL, tables=tables, dialect=b.name).compile_features(req, spine=[[k, day.isoformat()] for k in keys])
    except (QueryError, ModelError) as e:
        if "forward" in str(e) or "next row" in str(e):       # reads past as_of: refused by features only
            return
        want = _reference(dirty, req, by, keys, as_of, data)
        assert want is None or mixes_units(req, e), f"the engine refuses ({e}), the reference answers"
        return
    want = _reference(dirty, req, by, keys, as_of, data, f.unfilled)
    assert want is not None, "the reference refuses, the engine answers"
    try:
        rows = b.query(f.sql)
    except TooManyStages as e:            # Trino's limit of its server, as in the differential test
        warnings.warn(f"{b.name} refused a request: {e}", stacklevel=1)
        reject()
    assert all(r[0] == day and r[1] == as_of for r in rows)
    got, want = order([r[2:] for r in rows], 1), order(want, 1)
    assert len(got) == len(want), f"rows: engine {len(got)}, reference {len(want)}\n{f.sql}"
    for g, w in zip(got, want):
        assert all(same(x, y) for x, y in zip(g, w)), f"\nengine:    {g}\nreference: {w}\n{f.sql}"


def _reference(con, req: dict, by: list[str], keys: list, as_of: dt.date, data: Data, unfilled: tuple[str, ...] = ()) -> list[tuple] | None:
    """The spine's rows by the reference: the keys its table holds, each with the request's measures as of as_of, a key
    without rows with its value over none (emptied as the module's docstring says)."""
    key = by[0]
    dim = SPINE_REF.dimensions[key]
    src = SPINE_REF.source(dim.table)
    held = {r[0] for r in con.execute(f"SELECT DISTINCT {dim.expr} FROM {src} AS {dim.table}").fetchall()}
    ev = SpineEvaluator(data.m, con, data)
    ev.until, ev.spine_keys, ev.entity = as_of, frozenset(k for k in keys if k in held), key == "customer_id"
    ev.entity_rows = key if ev.entity else None
    try:
        rows = ev.answer({**req, "by": by, "as_of": as_of.isoformat(), "min_group": False})
    except Refused:
        return None
    rows = [r for r in rows if r[0] in ev.spine_keys]
    out = []
    for r in rows:
        added = (r[0],) not in ev.found
        values = list(r[1:])
        for j, name in enumerate(req["measures"]):
            if (added and (not req.get("fill", True) or name in unfilled)) or (ev.entity and not _lived(ev, name, r[0], as_of)):
                values[j] = None
        out.append((r[0], *values))
    return out


def _lived(ev: Evaluator, name: str, entity, as_of: dt.date) -> bool:
    """Whether the entity has a value of the measure as of as_of: its anchor (each anchor the measure counts lives from)
    on or before the last day its facts are known on, less the longest life window's days, as a dimension from a measure
    reads it (the reference's entity_values)."""
    from reference import Resolver
    node = Resolver(ev.m, ev.period, ev.as_of, ev.guards).ref(name)      # the request's period: a shift by it
    row = ev.data.by_key(ev.m.entity.table)[entity]
    for col, days in lives_by(ev.m, node).items():
        a = as_date(row[col])
        if a is None or a > ev.known_under(node, as_of - dt.timedelta(days=days), days):
            return False
    return True
