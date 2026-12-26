"""`as_of: data` in what the engine is asked (as_of_data.py): the methods that take a request read the day first and answer the
request as of it, with the note that says so."""
from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import Any, ParamSpec, TypeVar

from ..as_of_data import dated_by_data
from ..change import Split
from ..compiler import Compiled
from ..difference import Decomposition
from ..difference_side import Sides
from ..errors import QueryError
from ..features import Series
from ..notes import Note
from ..request_periods import asks_data
from ..result import Result
from ..revision import Revision
from .core import EngineCore

P = ParamSpec("P")
R = TypeVar("R")

REQUESTS = ("query", "request", "start", "end")         # the arguments that are requests
_ASKED: ContextVar[bool] = ContextVar("tables_asked", default=False)          # whether the catalog was asked for this answer
Noting = Result | Compiled | Series | Decomposition | Sides | Split | Revision


def can_read(engine: EngineCore, con: Any = None) -> bool:
    """Whether the engine can read the data: on a connection, or tables that are files, by a DuckDB of its own."""
    return con is not None or engine.con is not None or (engine.dialect.name == "duckdb" and bool(engine.tables))


def day_read(engine: EngineCore, request: Any, con: Any = None) -> tuple[Any, tuple[Note, ...]]:
    """A request with `as_of: data` as of the day read on the connection, and its note; any other as it is."""
    if not asks_data(request):
        return request, ()
    if not can_read(engine, con):
        raise QueryError("as_of: data is the last complete day of the data, read from it first: the engine has no connection; give it one "
                         "(`con`), or give the date")
    dated, note = dated_by_data(engine.model, request, lambda sql: engine._rows(sql, con), engine.tables, engine.dialect)
    return dated, (note,)


@contextmanager
def trusted() -> Iterator[None]:
    """Within it the catalog is not asked whether the tables were written to."""
    token = _ASKED.set(True)
    try:
        yield
    finally:
        _ASKED.reset(token)


def as_loaded(method: Callable[P, R]) -> Callable[P, R]:
    """The method of the engine as the data is now (EngineCore.as_loaded): the check of a key is not trusted of a table written to since."""
    signature = inspect.signature(method)

    @functools.wraps(method)
    def now(*args: P.args, **given: P.kwargs) -> R:
        if _ASKED.get():                 # a method of the engine called by another: asked once an answer
            return method(*args, **given)
        engine: Any = args[0]
        with trusted():
            rest: Any = (engine.as_loaded(signature.bind(*args, **given).arguments.get("con")), *args[1:])
            return method(*rest, **given)
    return now


def as_of_data(method: Callable[P, R]) -> Callable[P, R]:
    """The method with each request it is given as of a date: `as_of: data` read from the data first."""
    signature, loaded = inspect.signature(method), as_loaded(method)

    @functools.wraps(method)
    def dated(*args: P.args, **given: P.kwargs) -> R:
        if not any(asks_data(x) for x in (*args, *given.values())):
            return loaded(*args, **given)
        bound = signature.bind(*args, **given)
        engine: Any = args[0]
        said: list[str] = []
        for name in REQUESTS:
            if name in bound.arguments:
                bound.arguments[name], more = day_read(engine, bound.arguments[name], bound.arguments.get("con"))
                said += [n for n in more if n not in said]
        out = loaded(*bound.args, **bound.kwargs)
        if isinstance(out, Noting):
            notes: tuple[Any, ...] = (*said, *out.notes)
            return replace(out, notes=notes)
        return out
    return dated
