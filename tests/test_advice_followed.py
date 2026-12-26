"""What a refusal says to write is written, and asked (rustfix applies its suggestions and compiles them the same way). The alternatives of nearest.py are asked in
test_nearest.py; here it is the words of the message: `leave out "fill": false`, `leave one of them in `by``, `shift(1, week) moves the days as they are`. Drawn requests are
refused, each piece of advice is an edit of the request, and the edited request is answered, or refused for another reason, never for the same one."""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any

import compile_diff
import pytest
import test_calculations_differential as calculations
import test_differential as drawn
import test_hours_differential as hours

from maratus import Engine
from maratus.errors import QueryError

Request = dict[str, Any]


def without(req: Request, *names: str) -> Request:
    return {k: v for k, v in req.items() if k not in names}


def by_only(req: Request, keys: list[str]) -> Request:
    """The request by these keys alone: what named another key of `by` (sort, subtotals) goes with it."""
    return {**without(req, "sort", "subtotals", "limit"), "by": list(dict.fromkeys(keys))}


def rewritten(req: Request, old: str, new: str) -> Request:
    """A modifier written otherwise wherever the request has it, whatever blanks stand in it."""
    pattern = re.escape(old).replace(r"\ ", r"\s*")
    return json.loads(re.sub(pattern, new, json.dumps(req), flags=re.IGNORECASE))


def one_period(req: Request, m: re.Match[str]) -> Iterator[Request]:
    for left in m[1].split(" and "):
        yield by_only(req, [k for k in req["by"] if k == left or k not in m[1].split(" and ")])


def by_day(req: Request, m: re.Match[str]) -> Iterator[Request]:
    if {"hour", "minute"} & {*req["by"]}:
        yield by_only(req, ["day" if k in ("hour", "minute") else k for k in req["by"]])


def payback_condition(req: Request, m: re.Match[str]) -> Iterator[Request]:
    for written in re.findall(r'\{"\w+": (?:"[\d-]+"|true|false)\}', m[0]) or ['{"lt": 3}']:
        yield {**req, "having": {**req["having"], m[1]: json.loads(written)}}


# advice: (the words of the message, the requests they stand for)
ADVICE: dict[str, tuple[str, Callable[[Request, re.Match[str]], Iterator[Request]]]] = {
    "fill": (r'(?:leave out|not with) "fill": false', lambda r, m: iter([without(r, "fill")])),
    "totals": (r'`"totals": true` counts every row', lambda r, m: iter([{**r, "totals": True}])),
    "period": (r'give a `period` \("period": ("[^"]+")\)', lambda r, m: iter([{**r, "period": json.loads(m[1])}])),
    "one period": (r"goes along one period, and (\w+(?: and \w+)+) cut each other: leave one of them in `by`", one_period),
    "shift": (r"(shift\((-?\d+, \w+)\)) moves the days", lambda r, m: iter([rewritten(r, f"parallel({m[2]})", m[1])])),
    "unit": (r"shift\((-?\d+), \w+\)\)$", lambda r, m: iter([json.loads(re.sub(r",\s*period\)", ", month)", json.dumps(r)))])),
    "subtotals": (r'\("subtotals": true\)', lambda r, m: iter([{**r, "subtotals": True}])),
    "by day": (r"break it down by day", by_day),
    "payback": (r"^having\.(\S+?): payback .*compare it with a .*$", payback_condition),
}
# the strategy, and how often each piece of advice has to lead to an answer in it: with none followed the test would prove nothing
STRATEGIES = {"calculations": (calculations.calculated, {"fill": 8, "one period": 25, "payback": 3, "totals": 2, "shift": 2}), "requests": (drawn.requests, {}), "clock": (hours.clock_requests, {"by day": 10})}


def refusal(engine: Engine, req: Request) -> str:
    try:
        engine.compile(req)
    except QueryError as e:
        return str(e)
    return ""


def advised(req: Request, said: str) -> Iterator[tuple[str, Request]]:
    for name, (words, edits) in ADVICE.items():
        if m := re.search(words, said, re.DOTALL):
            yield from ((name, edit) for edit in edits(req, m))


@pytest.mark.parametrize("name", STRATEGIES)
def test_what_a_refusal_advises_is_not_refused_for_the_same_reason(name):
    (strategy, wanted), engine, answered = STRATEGIES[name], Engine(drawn.DIFF_MODEL, dialect="duckdb"), Counter()
    for seed in range(1, 41):                 # many short draws: a long one returns to the same few shapes
        for req in compile_diff._draw(strategy(), 12, seed):
            if said := refusal(engine, req):
                for advice, edit in advised(req, said):
                    again = refusal(engine, edit)
                    assert again != said, f"{advice}: the advice leads back to the refusal\n{json.dumps(req)}\n{said}\n{json.dumps(edit)}"
                    answered[advice] += not again
    assert not (short := {k: (answered[k], n) for k, n in wanted.items() if answered[k] < n}), f"too few of (answered, wanted): {short}"
