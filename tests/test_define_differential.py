"""Measures a request defines (`define`), against the reference evaluator: requests of the differential test with one or
two definitions read through modifiers, life windows, trims, formulas and nested use like any measure. The reference
reads a definition itself (define_reference.py) and answers the request as it answers one of a model's measures.

The definitions drawn are valid ones (their dimensions reach their fact; a dimension behind a bridge is a value only of a
distinct count, and of a condition, with `every` or without): refusals have their own tests (test_define.py); here the
engine must answer as the reference does."""
from __future__ import annotations

import copy
import datetime as dt

from define_reference import defined
from hypothesis import event
from hypothesis import strategies as st
from test_differential import (  # noqa: F401  (fixtures used by the tests below)
    AXES,
    BRIDGED,
    DIFF_MODEL,
    REF_MODEL,
    VALUES,
    allowed,
    case,
    compare,
    data,
    dirty,
    dirty_backend,
    references,
    requests,
    sharded,
)

M = DIFF_MODEL
EVENT_FACTS = [f.name for f in M.facts.values() if f.of is None and not f.interval]
# spent_bins: its lowest bin starts at -infinity, which the reference's SQL over rows (calc) cannot write as a literal
PLAIN = sorted(d for d in VALUES if d in M.dimensions and d not in AXES and d not in BRIDGED and d != "spent_bins")
TEXT = {d for d in PLAIN if all(isinstance(v, str) for v in VALUES[d])}
OF_MEASURES = sorted(n for n, x in M.measures.items() if x.base and not x.funnel and n != "last_order_day")
TEXTS = {"sittings", "day_sittings"} & {*OF_MEASURES}          # they count texts (the key of a session): no numbers to add up
RATIOS = {"aov": ["country", "acq_channel", "channel", "status"], "aov@paid": ["country", "status"], "arpu": ["country", "acq_channel"], "arpu@D30": ["country", "acq_channel"],
          "roas": ["channel"]}            # a ratio of sums -> dimensions whose groups divide both
NESTED_AGGS = ["sum", "count", "min", "max", "avg", "median", "stddev", "quantile(0.75)"]


def reaching(fact: str) -> list[str]:
    """The dimensions of the generator a fact reaches, each through one row (no bridge)."""
    f = M.facts[fact]
    return [d for d in PLAIN if M.reachable(f, M.dimensions[d]) and not M.many(f, M.dimensions[d])]


def bridged(fact: str) -> list[str]:
    """The dimensions of the generator a fact reaches through a bridge."""
    f = M.facts[fact]
    return sorted(d for d in BRIDGED if M.reachable(f, M.dimensions[d]) and M.many(f, M.dimensions[d]))


def condition(draw, dims: list[str], depth: int = 0) -> dict:
    """A definition's `filters` over the dimensions given: as those the differential test joins in a request."""
    if depth < 1 and draw(st.integers(0, 3)) == 0:
        return {draw(st.sampled_from(["or", "and"])): [condition(draw, dims, depth + 1) for _ in range(draw(st.integers(1, 2)))]}
    picked = draw(st.lists(st.sampled_from(dims), min_size=1, max_size=2, unique=True))
    return {d: valid(allowed(draw, d)) for d in picked}


def valid(spec: dict) -> dict:
    """A request's filter as a definition's: `between` open on both sides is refused (the request's own test draws it to
    see the refusal), here a definition is a valid one: a present value instead."""
    return {"empty": False} if isinstance(spec, dict) and spec.get("between") == [None, None] else spec


def _fact_of(spec: dict) -> str | None:
    """The fact an earlier definition counts (its own, or that of the measure it filters); None for a nested one."""
    if "fact" in spec:
        return str(spec["fact"])
    x = M.measures.get(str(spec.get("of")))
    return None if "per" in spec or x is None or x.fact not in M.facts else str(x.fact)


def definition(draw, earlier: dict[str, dict]) -> dict:
    kind = draw(st.sampled_from(["filtered", "filtered", "dimension", "values", "count", "nested", "split"]))
    if kind == "split":                # a ratio's change split by the groups of what each of its rows has one value of
        ratio = draw(st.sampled_from(sorted(RATIOS)))
        pers = draw(st.lists(st.sampled_from(RATIOS[ratio]), min_size=1, max_size=2, unique=True))
        compared = f"delta({draw(st.sampled_from(['-1, month', '-2, week', '-1, quarter', '1, month']))})"
        return {"of": f"{ratio}@{compared}", "agg": draw(st.sampled_from(["mix", "rate"])), "per": pers if len(pers) > 1 else pers[0]}
    if kind == "nested":
        of = draw(st.sampled_from(["revenue", "orders", "avg_order", "buyers", *earlier]))
        fact = _fact_of(earlier[of]) if of in earlier else None
        # per what the fact reaches (ad spend reaches no country and has no entity: refused, test_define.py)
        pers = [p for p in ["entity", "country", "day"] if fact is None or p == "day" or (p == "entity" and M.facts[fact].entity)
                or (p == "country" and "country" in reaching(fact))]
        return {"of": of, "agg": draw(st.sampled_from(NESTED_AGGS)), "per": draw(st.sampled_from(pers))}
    if kind == "filtered":
        of = draw(st.sampled_from(OF_MEASURES))
        x = M.measures[of]
        out: dict = {"of": of}
        dims = [*reaching(x.fact), *bridged(x.fact)] if x.fact in M.facts else []
        if dims and draw(st.integers(0, 4)):
            out["filters"] = condition(draw, dims)
        if x.expr is not None and x.on is None and x.expr.strip() != "1" and draw(st.integers(0, 2)) == 0:
            aggs = ["count"] if of in TEXTS else ["sum", "avg", "min", "max", "count", "count_distinct", "median"]
            out["agg"] = draw(st.sampled_from([a for a in aggs if a != x.agg]))
        if len(out) == 1:          # the same as the measure: refused, so something is new
            out["agg"] = "count" if x.agg != "count" and x.expr is not None and x.on is None else None
            if out["agg"] is None:
                return definition(draw, earlier)
        return out
    fact = draw(st.sampled_from(EVENT_FACTS))
    dims = reaching(fact)
    out = {"fact": fact}
    values = bridged(fact)
    dims = [*dims, *values]
    if kind == "values" and values:          # a distinct count of a dimension with several values per row
        out |= {"of": draw(st.sampled_from(values)), "agg": "count_distinct"}
    elif kind == "dimension" and reaching(fact):
        d = draw(st.sampled_from(reaching(fact)))
        # a text's min or max is no number to divide or add up (as last_order_day is not drawn): counted only
        aggs = ["count", "count_distinct"] if d in TEXT else ["count", "count_distinct", "min", "max", "sum", "avg", "median"]
        out |= {"of": d, "agg": draw(st.sampled_from(aggs))}
    if dims and (len(out) == 1 or draw(st.booleans())):
        out["filters"] = condition(draw, dims)
    return out


COUNTED = ["orders", "orders@paid", "orders@no_whales", "visits_de", "events_n", "orders_each"]      # whole numbers: conditions on them do not hang on a last bit
BINS = [[0, 1, 3], {"quantiles": 3}, {"quantiles": 2, "among": {"country": ["DE", "FR"]}}]
TAKEN = {"first_channel": ["paid", "organic"], "last_status": ["completed", "refunded"], "first_plan": ["basic", "legacy"]}


def group(draw, as_of: str) -> tuple[dict, list]:
    """(a definition of a value per entity in a window, filters on it): a count, or a first or last value; the window starts by as_of or a little
    after it (refused by both), or follows the request's period."""
    last = dt.date.fromisoformat(as_of)
    if draw(st.integers(0, 4)):
        first = last - dt.timedelta(days=draw(st.integers(-2, 100)))
        window: object = [str(first), str(first + dt.timedelta(days=draw(st.sampled_from([0, 6, 27, 59]))))]
    else:
        window = draw(st.sampled_from(["request", "as_of", {"unit": "month", "from": -1, "to": -1}, {"unit": "week", "from": -2, "to": 0}]))
    if draw(st.integers(0, 3)) == 0:
        d = draw(st.sampled_from(sorted(TAKEN)))
        return {"of": d, "period": window}, [TAKEN[d], TAKEN[d][:1], {"empty": True}, {"not": TAKEN[d][:1]}]
    out = {"measure": draw(st.sampled_from(COUNTED)), "period": window, **({"bins": draw(st.sampled_from(BINS))} if draw(st.integers(0, 2)) == 0 else {})}
    return out, [0, {"gt": 0}, {"gt": 0}, {"between": [1, 3]}, {"empty": True}]


@st.composite
def define_requests(draw):
    """A request of the differential test with definitions, one or two of its measures replaced by them (with the
    modifiers drawn for those), maybe one reading the other."""
    req = copy.deepcopy(draw(requests()))
    define: dict[str, dict] = {}
    for n in range(draw(st.integers(1, 2))):
        define[f"dm{n + 1}"] = definition(draw, dict(define))
    req["define"] = define
    for n in range(draw(st.sampled_from([0, 0, 1, 2]))):           # groups of customers by what they did in a window: a filter, a key, a definition's filter
        define[name := f"dg{n + 1}"], conditions = group(draw, req["as_of"])
        if define[name].get("measure") == "visits_de":
            define["visits_de"] = {"of": "orders", "filters": {"country": ["DE"]}}
        where = draw(st.sampled_from(["filters", "filters", "by", "joined"]))
        if where == "by" and len(req["by"]) < 2 and "subtotals" not in req:
            req["by"] = [*req["by"], name]
        elif where == "joined" and "filters" not in define["dm1"] and "fact" in define["dm1"] and M.facts[define["dm1"]["fact"]].entity:
            define["dm1"]["filters"] = {name: draw(st.sampled_from(conditions))}
        else:
            req["filters"] = {**req.get("filters", {}), name: draw(st.sampled_from(conditions))}
        event("a group in a window")
    event(f"a distinct count of a dimension behind a bridge: {any(d.get('of') in BRIDGED for d in define.values())}")
    event(f"every in a definition: {any(chr(39) + 'every' + chr(39) in str(d.get('filters')) for d in define.values())}")
    names = [n for n in define if n.startswith("dm")]
    measures = list(req["measures"])
    for j in range(min(len(measures), draw(st.integers(1, 2)))):
        ref = draw(references())
        new = "@".join([draw(st.sampled_from(names)), *ref.split("@")[1:]])
        match req.get("sort"):                                                              # sorted by the measure replaced
            case str(by) if by == measures[j]:
                req["sort"] = new
            case [str(by), str(way)] if by == measures[j]:
                req["sort"] = [new, way]
            case [[_, _], *_] as pairs:
                req["sort"] = [[new if by == measures[j] else by, way] for by, way in pairs]
        if measures[j] in req.get("having", {}):
            req["having"].setdefault(new, req["having"].pop(measures[j]))
        measures[j] = new
    req["measures"] = list(dict.fromkeys(measures))
    return req


@case({"measures": ["dm1@D7@paid", "dm2"], "by": ["acq_channel"], "as_of": "2026-05-01",
       "define": {"dm1": {"of": "revenue", "filters": {"country": ["DE"]}}, "dm2": {"fact": "orders", "of": "agency", "agg": "count_distinct"}}})
@case({"measures": ["dm1", "dm2@no_whales"], "by": ["month"], "as_of": "2026-05-01",
       "define": {"dm1": {"of": "amount", "fact": "orders", "agg": "max", "filters": {"or": [{"status": ["refunded"]}, {"acq_channel": ["paid"]}]}},
                  "dm2": {"of": "dm1", "agg": "avg", "per": "entity"}}})
# a nested measure cut to days after as_of (`@after`) is empty, not 0, as a plain one is (SEMANTICS section 2; a drawn case,
# 16 Dec 2026: the reference said 0, the sum over no group, where the engine was empty)
@case({"measures": ["dm1@after(2026-01-20)", "dm1", "orders@after(2026-01-20)"], "by": ["channel"], "as_of": "2026-01-15",
       "define": {"dm1": {"of": "orders", "agg": "sum", "per": "day"}}})
# a trim ranked by a state, by the hour of the day: the state is read on a day, hour 0 (a drawn case, 17 Dec 2026: the
# statement read the time of the state's rows, which they do not have: "__wall" not found)
@case({"measures": ["dm1", "dm1@no_top_mrr@ignore(segment)@parallel(-1, month)"], "by": ["acq_campaigns__channel", "hour_of_day"], "as_of": "2026-05-11",
       "period": ["2026-01-03", "2026-02-26"], "cohort": ["2026-04-25", "2026-04-28"], "filters": {"period_orders": {"empty": False}, "spent": {"lt": 0}},
       "sample": 0.25, "formulas": {"f1": "coalesce(revenue_per_day@vip@big_spender, 0) + 2.5"}, "limit": 1,
       "define": {"dm1": {"fact": "events", "filters": {"and": [{"acq_channel": {"in": ["organic", "paid"]}}, {"spender": {"empty": True}}]}},
                  "dm2": {"fact": "price_tags", "of": "price_then", "agg": "count"}}})
# a distinct count of dimensions behind two bridges under a filter on one, and `every` in a definition and in the request's
# `where` (silently "one of the values" in the engine and in the reference until 22 Dec 2026)
@case({"measures": ["dm1", "dm2"], "by": ["month"], "as_of": "2026-05-01", "filters": {"segment": ["b2b", "newsletter"]},
       "define": {"dm1": {"fact": "events", "of": "segment", "agg": "count_distinct"}, "dm2": {"fact": "events", "of": "category", "agg": "count_distinct"}}})
@case({"measures": ["dm1", "dm2@D30", "revenue"], "by": ["segment"], "as_of": "2026-05-01", "totals": True,
       "filters": {"or": [{"segment": {"in": ["b2b", "vip"], "every": True}}, {"country": ["FR"]}]},
       "define": {"dm1": {"fact": "orders", "of": "segment", "agg": "count_distinct"},
                  "dm2": {"of": "revenue", "filters": {"segment": {"not": ["vip"], "every": True}}}}})
@case({"measures": ["dm1", "dm1@ignore(segment)", "dm2"], "by": ["category"], "as_of": "2026-05-01", "filters": {"and": [{"segment": {"not": ["vip"], "every": True}}]},
       "define": {"dm1": {"fact": "events", "of": "segment", "agg": "count_distinct"}, "dm2": {"of": "dm1", "agg": "max", "per": "entity"}}})
@case({"measures": ["dm1", "dm1@came_paid@relative_change(-1, fiscal_quarter)", "spent_each@days_capped", "later_steps@share(vip)"], "by": [], "as_of": "2026-02-07",
       "define": {"dm1": {"fact": "orders", "of": "order_pairs", "agg": "min", "filters": {"amount_band": {"in": [120.5, 40]}, "currency": {"not": ["EUR"], "empty": False}}}}})
# those who ordered in January and not in February, the channel their orders of March came by; a key, a filter and a definition's own filter
@case({"measures": ["revenue", "dm1", "orders@no_whales"], "by": ["dg3"], "period": ["2026-03-01", "2026-04-30"], "as_of": "2026-04-30", "totals": True,
       "filters": {"dg1": {"gt": 0}},
       "define": {"dm1": {"fact": "orders", "filters": {"dg2": 0}}, "dg1": {"measure": "orders", "period": ["2026-01-01", "2026-01-31"]},
                  "dg2": {"measure": "orders@paid", "period": ["2026-02-01", "2026-02-28"]}, "dg3": {"of": "first_channel", "period": ["2026-03-01", "2026-03-31"]}}})
# the change of a ratio in its parts: by a key that is not a group, by one that is, with the rest of the rows and the total
@case({"measures": ["dm1", "dm2", "aov@delta(-1, month)"], "by": ["month"], "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-04-20", "totals": True,
       "define": {"dm1": {"of": "aov@delta(-1, month)", "agg": "mix", "per": ["country", "status"]}, "dm2": {"of": "aov@delta(-1, month)", "agg": "rate", "per": ["country", "status"]}}})
@case({"measures": ["dm1@paid", "dm2"], "by": ["acq_channel", "channel"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-20", "totals": True, "limit": 3, "others": True,
       "define": {"dm1": {"of": "aov@delta(-1, month)", "agg": "mix", "per": "channel"}, "dm2": {"of": "roas@delta(-1, month)", "agg": "rate", "per": "channel"}}})
@case({"measures": ["buyers", "revenue_per_day"], "by": ["month"], "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-03-10",
       "filters": {"dg1": {"between": [1, 3]}, "dg2": 0},
       "define": {"dg1": {"measure": "orders", "period": {"unit": "month", "from": -1, "to": -1}}, "dg2": {"measure": "events_n", "period": ["2026-03-09", "2026-03-31"]}}})
@sharded(define_requests)
def test_defined_against_reference(dirty, dirty_backend, data, req):  # noqa: F811  (the fixtures imported above)
    compare(dirty, dirty_backend, data, req, models=(DIFF_MODEL, defined(REF_MODEL, req["define"])))
