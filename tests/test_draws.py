"""What the drawn tests draw: a differential test compares a number only when the engine answers the request, so a strategy that is mostly
refused, or never reaches a feature with an answer, passes and proves nothing (22 Dec 2026: a third of the cohort triangles was answered,
a survival curve in 2 requests of 300). Compiles the requests on DuckDB, runs nothing."""
import json
import re
from collections import Counter

import compile_diff
import pytest
import test_calculations_differential as calculations
import test_chart_differential as charts
import test_define_differential as defined
import test_differential as drawn
import test_each_event as around
import test_hours_differential as hours
import test_window_in_hours as lives

from maratus import Engine, ModelError
from maratus.errors import QueryError

N, SEEDS = 60, (1, 2, 3)                   # one long draw returns to the same few shapes; three short ones differ
# `requests` and `clock` are asked for the most kinds, and three runs were a lottery: a name added to what is drawn gives other requests, and with two nested measures more
# (23 Dec 2026) 5 of 136 had a shift, 1 answered, where the commit before had 14 and 12. Thirty short runs: 22 answered at the least over ten sets of seeds;
# of `clock`, 20 with a scope where three runs gave 4; of `triangles`, 17 with `projected` at the least over five sets where three runs gave 4 (31 Dec 2026)
DRAWS = dict.fromkeys(("requests", "clock", "triangles", "define", "calculations"), (10, tuple(range(1, 31))))
# strategy: (its requests, the model, the least share of them answered, what must be answered at least so many times)
STRATEGIES = {
    "requests": (drawn.requests, drawn.DIFF_MODEL, 0.6, {"period": 20, "cohort": 10, "filters": 10, "or, and": 5, "sample": 5, "timezone": 5, "totals": 5, "having": 5, "subtotals": 3,
                                                         "sort": 5, "limit": 5, "@life": 5, "@trim": 5, "@window": 5, "@shift": 3, "@scope": 5, "@compared": 5, "over rows": 10}),
    "windows": (drawn.window_requests, drawn.DIFF_MODEL, 0.5, {"@window": 60, "@trim": 5, "@shift": 5}),
    "triangles": (drawn.triangle_requests, drawn.DIFF_MODEL, 0.5, {"survival": 5, "projected": 5, "cohort key": 20, "@trim": 3}),
    "nested": (drawn.nested_requests, drawn.DIFF_MODEL, 0.5, {"nested": 60, "@life": 3, "@trim": 3}),
    "sampled": (drawn.sampled_requests, drawn.DIFF_MODEL, 0.5, {"sample": 60}),
    "clock": (hours.clock_requests, drawn.DIFF_MODEL, 0.7, {"hour": 40, "minute": 25, "an empty time": 8, "timezone": 20, "totals": 10, "having": 5, "@shift": 8, "@scope": 8, "over rows": 10}),
    # a row whose date is a day before or after its `time`, in a window that reads the time (none was drawn until 22 Dec 2026)
    "lives in hours": (lives.hour_requests, lives.HOURS_MODEL, 0.6, {"@life": 60, "hours off the day": 15}),
    "each": (around.each_requests, around.EACH_MODEL, 0.6, {"@life": 60, "hours off the day": 8}),
    "chart": (charts.chart_requests, drawn.DIFF_MODEL, 0.75, {"chart": 60, "totals": 10, "sort": 10, "having": 5, "subtotals": 5, "formulas": 10}),
    # a calculation over the rows in every request: each kind has to come to an answer, along two keys of the calendar too (26 Dec 2026: `requests` alone gave an answer with `streak` in
    # 3 of 1500, none by `year`)
    "calculations": (calculations.calculated, drawn.DIFF_MODEL, 0.6, {"over rows": 60, "two calendar keys": 30, "year": 15, "having": 15, "sort": 15, "limit": 15, "totals": 15, "subtotals": 5,
                                                                      **dict.fromkeys(calculations.SHAPES, 3)}),
    "define": (defined.define_requests, drawn.DIFF_MODEL, 0.55, {"define": 60}),     # a calendar key drawn into a definition is refused
    "min_group": (drawn.min_group_requests, drawn.MIN_GROUP_MODEL, 0.6, {}),
    "marked": (drawn.marked_requests, drawn.MARKED_MODEL, 0.55, {}),
}
CALENDAR = {"year", "quarter", "month", "week", "day", "fiscal_year", "fiscal_quarter", "retail_quarter", "retail_month"}
KINDS = {"@life": r"@(D|DAY|W|M)\d|@life\(", "@window": r"@(last|to_date)\b", "@shift": r"@(shift|parallel)\(", "@scope": r"@(total|by|ignore)\b",
         "@compared": r"@(share|delta|relative_change)\b", "@trim": "@(" + "|".join(drawn.TRIMS) + r")\b",
         "over rows": r"\b(running|rank|first|previous|next|payback|average|forecast\w*|zscore|anomaly|expected\w*)\(",
         "an empty time": r"\bsold_n\b", "hours off the day": r"\bsold_n\b.*, hour\)", "survival": r"\bsurvival\w*\(", "projected": r"\bprojected\w*\(",
         **{k: rf"\b{k}\w*\(" for k in calculations.SHAPES if k != "survival"}}


def features(req: dict) -> set[str]:
    refs = " ".join([*req["measures"], *(req.get("formulas") or {}).values()])
    out = {k for k, pattern in KINDS.items() if re.search(pattern, refs)} | {k for k, v in req.items() if v}
    out |= {"or, and"} if {"or", "and"} & set(req.get("filters") or {}) else set()
    out |= {"hour", "minute"} & {*req.get("by", [])}
    if len([b for b in req["by"] if b in CALENDAR or str(b).startswith("cohort_")]) > 1:
        out.add("two calendar keys")
    if "year" in req["by"]:
        out.add("year")
    if any(str(b).startswith("cohort_") for b in req.get("by", [])):
        out.add("cohort key")
    nested = (drawn.DIFF_MODEL.measures.get(m.split("@")[0]) for m in req["measures"])
    return out | ({"nested"} if any(m is not None and m.per for m in nested) else set())


@pytest.mark.parametrize("name", STRATEGIES)
def test_the_requests_drawn_are_answered(name):
    strategy, model, least, wanted = STRATEGIES[name]
    n, seeds = DRAWS.get(name, (N, SEEDS))
    engine, answered, reached, refused = Engine(model, dialect="duckdb"), 0, Counter(), Counter()
    drawn_once = {json.dumps(r, sort_keys=True, default=str): r for seed in seeds for r in compile_diff._draw(strategy(), n, seed)}    # `sharded` checks a request once
    requests = list(drawn_once.values())
    for req in requests:
        try:
            engine.compile(req)
        except (QueryError, ModelError) as e:
            refused[re.sub(r"'[^']*'|\S*@\S+|\d+", "...", str(e))[:100]] += 1
        else:
            answered += 1
            reached.update(features(req))
    short = {k: (reached[k], n) for k, n in wanted.items() if reached[k] < n}
    assert answered >= least * len(requests) and not short, f"{answered} of {len(requests)} answered; too few of (seen, wanted): {short}; refused most for: {refused.most_common(5)}"
