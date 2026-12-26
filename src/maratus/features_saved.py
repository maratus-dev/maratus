"""A saved request as what `materialize` writes: a plain request, or with `dates` a feature table (docs/design/features.md,
"Saved feature requests"). `check`'s rollup notes and `model_diff` compile and run it through here, so that a feature
request is read as the table of its dates, its rows the entity's key and each date, not as one answer of its request.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .compiler import compile_query
from .dialect import DialectLike
from .features import compile_features, step_dates
from .model import DateSteps, Model, Saved
from .request import Compiled

if TYPE_CHECKING:
    from . import Engine
    from .result import Result


@dataclass(frozen=True, slots=True)
class FeatureBody:
    """A saved feature request: its request and the dates it is written as of (the moving ones resolved)."""
    request: dict[str, Any]
    dates: tuple[dt.date, ...]

    def shown(self) -> dict[str, Any]:
        """As the model writes it, the dates resolved: what a difference of the saved request shows."""
        return {"request": self.request, "dates": [d.isoformat() for d in self.dates]}


Body = dict[str, Any] | FeatureBody


def saved_dates(model: Model, s: Saved) -> tuple[dt.date, ...] | None:
    """The dates a saved feature request is written as of: its list, or the last period ends as of the model's default
    day (today minus as_of_lag), as `materialize` reads them; None for a plain saved request."""
    if isinstance(s.dates, DateSteps):
        return step_dates(s.dates, model.default_as_of(), model.calendar)
    return s.dates


def saved_body(model: Model, s: Saved) -> Body:
    """The request a saved one stands for: the plain request, or the feature table of its dates."""
    dates = saved_dates(model, s)
    return s.request if dates is None else FeatureBody(s.request, dates)


def compile_body(model: Model, body: Body, tables: dict[str, str] | None, dialect: DialectLike, rollups: dict[str, Any] | None,
                 key_checks: Mapping[str, int] | None = None) -> Compiled:
    """The statement of a request or of a feature table, as Compiled: a feature table's keys are as_of and the entity's
    key (its request's `by`), its as_of the last date, its rollups those its dates read."""
    if not isinstance(body, FeatureBody):
        return compile_query(model, body, tables, dialect, rollups, key_checks=key_checks)
    f = compile_features(model, body.request, body.dates, tables, dialect, rollups=rollups)
    return Compiled(f.sql, f.columns, tuple(f.notes), f.keys, f.dates[-1], rollups=f.rollups)


def run_body(engine: Engine, body: Body) -> Result:
    """The answer of a request, or the feature table of a saved feature request (one row per key and date)."""
    return engine.features(body.request, body.dates) if isinstance(body, FeatureBody) else engine.run(body)
