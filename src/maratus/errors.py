"""The errors a request can raise (each with a stable code), and the names an unknown word probably meant."""
from __future__ import annotations

import difflib
import functools
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from .model import CLOCK_UNITS, GRAINS, PART_OF, Model

if TYPE_CHECKING:
    from .nearest import Alternative

P = ParamSpec("P")
R = TypeVar("R")


class QueryError(ValueError):
    """The query does not fit the model. `code` is stable (QUERY_ERRORS) for a program to branch on, the text is for
    people and may change; `suggestion` is the name probably meant, when an unknown one is close to one of the model;
    `alternatives` the nearest requests the model answers (nearest.py)."""
    code = "BAD_VALUE"

    def __init__(self, message: str, suggestion: str | None = None):
        super().__init__(message + (f"; did you mean {suggestion}?" if suggestion else ""))
        self.suggestion = suggestion
        self.asked: tuple[Model, Any, dict[str, str] | None, Any] | None = None     # (model, request, tables, dialect) compile_query refused
        self._alternatives: tuple[Alternative, ...] | None = None

    def ask(self, model: Model, request: Any, tables: dict[str, str] | None, dialect: Any) -> None:
        """Remember the request this refusal is of (the first compile_query to see it), for its alternatives."""
        if self.asked is None:
            self.asked = (model, request, tables, dialect)

    @property
    def alternatives(self) -> tuple[Alternative, ...]:
        """The nearest requests the model answers, each compiled, the nearest first (at most a few): computed when first
        read, so that a refusal costs nothing more until then. Empty for a refusal of something else than a request
        compile_query was given (a tool's own argument), and for a malformed request."""
        if self._alternatives is None:
            from .nearest import alternatives
            self._alternatives = alternatives(self)
        return self._alternatives

    def alternatives_to(self, request: Any) -> tuple[Alternative, ...]:
        """The alternatives of the request as its caller wrote it, when compile_query was given a copy changed on the way
        (a server's cap on `limit`): an alternative changes only what its change says."""
        from .nearest import alternatives
        return alternatives(self, request)

    def __reduce__(self) -> tuple[Any, ...]:
        """Pickled without the model and request it remembers."""
        return type(self), self.args, {"suggestion": self.suggestion, "asked": None, "_alternatives": self._alternatives}


class UnknownKey(QueryError):
    code = "UNKNOWN_KEY"


class UnknownMeasure(QueryError):
    code = "UNKNOWN_MEASURE"


class UnknownDimension(QueryError):
    code = "UNKNOWN_DIMENSION"


class UnknownModifier(QueryError):
    code = "UNKNOWN_MODIFIER"


class Conflict(QueryError):
    code = "CONFLICT"


class NeedsPeriod(QueryError):
    code = "NEEDS_PERIOD"


class BadFormula(QueryError):
    code = "BAD_FORMULA"


class ModelMisfit(QueryError):
    """The database refused the statement because the model does not fit it (binds.py): not the request's fault."""
    code = "MODEL_MISFIT"


class ModelWarning(UserWarning):
    """An engine made with a connection whose tables the model does not fit: what does not, by name (binds.py)."""


QUERY_ERRORS = {
    "BAD_VALUE": "a key of the request has a value of the wrong kind or out of range (a date, a limit, a filter's values)",
    "UNKNOWN_KEY": "the request has a key requests do not have",
    "UNKNOWN_MEASURE": "a measure the model does not have",
    "UNKNOWN_DIMENSION": "a dimension the model does not have (or a step of life, a stage, in a model without an entity)",
    "UNKNOWN_MODIFIER": "a modifier the model does not have",
    "CONFLICT": "modifiers or keys that do not go together (two life windows, a window over dates with a trim and a shift, totals without by, sort_groups without subtotals)",
    "NEEDS_PERIOD": "a fact the model reads only for a period, asked without one or for a longer one",
    "BAD_FORMULA": "a formula of the request is not valid, or uses what a formula may not",
    "MODEL_MISFIT": "the database refused the statement because the model does not fit it: a table or a column that is not there, a date kept as text, an average of text",
}


def dated(f: Callable[P, R]) -> Callable[P, R]:
    """A function that compiles a request, with the dates it counts from the request's past Python's (years 1 to 9999)
    refused as a QueryError: as_of 0001-01-01 with a life window, `period` in 9999 by week, a period shifted before the
    year 1. The dates a request may give are not narrowed further: every database holds dates of those years."""
    @functools.wraps(f)
    def checked(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return f(*args, **kwargs)
        except OverflowError as e:
            raise QueryError(f"a date of the request, or one the engine counts from it (a life window, a shift, a relative period), falls "
                             f"outside the years 1 to 9999: {e}") from e
    return checked


def _suggest(word: Any, words: dict[str, str]) -> str | None:
    """The name probably meant by an unknown word: a name or a synonym in other case, else the closest one."""
    if not isinstance(word, str) or not word:
        return None
    low = {k.lower(): v for k, v in words.items()}
    close = [word.lower()] if word.lower() in low else difflib.get_close_matches(word.lower(), list(low), n=1, cutoff=0.75)
    return low[close[0]] if close else None


def _measure_words(model: Model) -> dict[str, str]:
    return {**{s: n for n, m in model.measures.items() for s in m.synonyms}, **{n: n for n in model.measures}}


def _dimension_words(model: Model, calendar: bool = True) -> dict[str, str]:
    """Names and synonyms of the model's dimensions; with `calendar`, the calendar keys too (filters and values take none)."""
    units = model.calendar.units
    keys = [*units, *CLOCK_UNITS, *(f"cohort_{g}" for g in units)] + ([*model.own_keys, *(f"stage_{g}" for g in units), *(f"lifecycle_{g}" for g in GRAINS)]
                                                          if model.entity else [])
    return {**{s: n for n, d in model.dimensions.items() for s in d.synonyms}, **{n: n for n in [*model.dimensions, *PART_OF, *(keys if calendar else [])]}}
