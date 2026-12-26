"""A request as a Python call writes it: `engine.show("revenue", by="month", as_of="2026-03-31")`, the measures first and every other key of a request
as a keyword. `short` makes it the mapping a request is everywhere else (JSON, the MCP tools, the command line) before the method sees it."""
from __future__ import annotations

import datetime as dt
import functools
import inspect
from collections.abc import Callable, Sequence
from typing import Any, ParamSpec, TypeAlias, TypedDict, TypeVar

from ..errors import QueryError
from ..limits import shallow
from ..request import Query, known_keys

P = ParamSpec("P")
R = TypeVar("R")

Asked: TypeAlias = Query | dict[str, Any] | str | Sequence[str]        # a request, or the measures of one whose other keys are keywords


class RequestKeys(TypedDict, total=False):
    """The keys of a request but `measures`, for the keywords of a call (an editor completes them); what each takes is in docs/reference.md."""
    by: str | Sequence[str]
    period: str | Sequence[Any]
    cohort: str | Sequence[Any]
    filters: dict[str, Any]
    as_of: str | dt.date
    sort: str | Sequence[Any]
    limit: int
    totals: bool | str
    subtotals: bool | str | Sequence[Any]
    fill: bool
    guards: bool
    min_group: bool
    having: dict[str, Any]
    formulas: dict[str, str]
    snapshot: int
    entity: str
    anchor: str
    sort_groups: bool
    approximate: bool | Sequence[str]
    sample: float | str | dict[str, Any]
    intervals: bool | float | dict[str, Any]
    timezone: str
    define: dict[str, dict[str, Any]]
    known_as_of: str | dt.date
    experiment: str
    candidates: dict[str, Any]
    chart: dict[str, Any]
    others: bool


def request_of(given: Any, keys: dict[str, Any]) -> Any:
    """The mapping of a request written short: one measure or a list of them, with its other keys; anything else as it is, and then without keys beside it."""
    shallow(given)
    shallow(keys)
    if isinstance(given, (str, list, tuple)):
        if "measures" in keys:
            raise QueryError("measures: given twice, first in the call and by name: write them once, first")
        by = {"by": _listed(keys["by"])} if "by" in keys else {}
        return {"measures": _listed(given), **keys, **by}
    if keys:
        known_keys(keys)
        raise QueryError(f"query: a mapping is the whole request, and it has {', '.join(keys)} given beside it: write everything into the mapping "
                         '({"measures": ["revenue"], "by": ["month"]}), or the measures first and the other keys by name ("revenue", by="month")')
    return given


def _listed(names: Any) -> Any:
    return [names] if isinstance(names, str) else list(names) if isinstance(names, tuple) else names


def short(method: Callable[P, R]) -> Callable[P, R]:
    """The method, whose first argument is a request and whose `**keys` are RequestKeys, with the two made one mapping: its body never sees `keys`."""
    parameters = [p for p in inspect.signature(method).parameters.values() if p.kind is not p.VAR_KEYWORD]
    first, own = parameters[1].name, {p.name for p in parameters}

    @functools.wraps(method)
    def asked(*args: P.args, **given: P.kwargs) -> R:
        rest: Any = {k: v for k, v in given.items() if k in own}
        keys = {k: v for k, v in given.items() if k not in own}
        engine_and_more: Any = args
        if len(args) > 1:
            engine_and_more = (args[0], request_of(args[1], keys), *args[2:])
        elif first in rest:
            rest[first] = request_of(rest[first], keys)
        elif keys:
            raise QueryError(f'query: the measures of the request come first, before {next(iter(keys))}: ("revenue", by="month"), or (["revenue", "orders"], by="month")')
        return method(*engine_and_more, **rest)
    return asked
