"""The columns that say what a forecast chose for each series: its factors (`auto`: <measure>__alpha ...), its method
(forecast(x, n, auto): <measure>__method), and the notes read from them (docs/design/forecasts.md)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from . import sqltree as t
from .calcs_forecast_words import BEST
from .calcs_held import Pick
from .calcs_smooth import FACTORS, Run
from .dialect import DuckDB
from .errors import Conflict
from .model import Model
from .notes import Note

if TYPE_CHECKING:
    from .request import Query

KNOWN = (*FACTORS, "phi")      # the factors a column may show, `<measure>__<factor>`


def chosen_columns(model: Model, q: Query) -> list[tuple[str, str, int]]:
    """The columns of the factors chosen (`auto`) for the request's measures that hold such a forecast: (measure, column,
    j: alpha 0, beta 1, gamma 2), `<measure>__alpha` and so on, after the measures and their intervals; of the method
    chosen (`forecast(x, n, auto)`): (measure, `<measure>__method`, -1), then with the smoothing methods in the race the
    factors of the one chosen (phi 3); of the season found (`season, auto`): (measure, `<measure>__season`, -2). Refused where a measure holds two (their columns would have one name)."""
    from .calc_words import _calc
    from .resolve import Resolver
    if not any(x.expr and BEST in x.expr.lower() for x in model.measures.values()):
        return []
    r = Resolver(model, q.guards, q.period)
    out = []
    for name in q.measures:
        found = [c.forecast for node in r.ref(name).walk()
                 if (c := _calc(node)) is not None and c.forecast is not None and (c.forecast.chosen or c.forecast.found or c.forecast.method == "auto")]
        if len(found) > 1:
            raise Conflict(f"{name}: two forecasts whose factors are chosen ({BEST}), or whose method or season is, in one measure: the columns of what "
                           f"they choose are named after the measure; give each its own formula")
        if found and found[0].method == "auto":
            out.append((name, f"{name}__method", -1))
            out += [(name, f"{name}__{x}", j) for j, x in enumerate(KNOWN)] if found[0].wide else []
        elif found:
            out += [(name, f"{name}__{x}", j) for j, x in enumerate(found[0].factors if found[0].chosen else ())]
            out += [(name, f"{name}__season", -2)] if found[0].found else []
    return out


def chosen_sql_t(model: Model, q: Query, owner: Mapping[str, Run | exp.Expr], d: DuckDB) -> list[exp.Expr]:
    """The columns of chosen_columns: a factor of the run a measure's forecast chose (`owner`, by the measure),
    what its forecast(x, n, auto) chose (by the column, calcs_auto.py), empty where the statement
    computes none (a total row)."""
    out: list[exp.Expr] = []
    for m, col, j in chosen_columns(model, q):
        got = owner.get(col, owner.get(m))
        if isinstance(got, exp.Expr):
            out.append(t.alias(t.fresh(got), col))
        else:
            out.append(t.alias(t.col(got.factor(j), quoted=False) if isinstance(got, Run) and j >= 0 else
                               d.null_of_t("VARCHAR" if j == -1 else "BIGINT" if j == -2 else "DOUBLE"), col))
    return out


def owned_t(name: str, runs: list[Run], picks: list[Pick]) -> dict[str, Run | exp.Expr]:
    """The measure `name`'s forecast whose factors or method its columns show: the run whose factors are chosen and
    not held out (a backtest's), by the measure, or the trees of what forecast(x, n, auto) chose, by their columns; among
    those its formula added."""
    shown = [r for r in runs if r.params is None and not r.held]
    out: dict[str, Run | exp.Expr] = {f"{name}__{p.what}": p.value for p in picks}
    if shown:
        out[name] = shown[-1]
    return out


def factors_note(columns: tuple[str, ...], keys: tuple[str, ...], rows: tuple[tuple[Any, ...], ...], date: str | None) -> list[Note]:
    """FORECAST_FACTORS: the factors chosen for each series, from the answer's rows (their columns `<measure>__alpha`
    and so on; a series is a value of the keys but `date`, the key the forecasts go along), at most 12 series a measure;
    FORECAST_METHOD: the method chosen (`<measure>__method`); FORECAST_SEASON: the season found (`<measure>__season`)."""
    out = []
    for m in (c.rsplit("__", 1)[0] for c in columns if c.endswith("__season")):
        j = columns.index(f"{m}__season")
        lengths = {tuple((k, r[columns.index(k)]) for k in keys if k != date): r[j] for r in rows if r[j] is not None}
        said = [f"{v} periods" + (f" for {', '.join(f'{k} {x}' for k, x in s)}" if s else "") for s, v in list(lengths.items())[:12]]
        more = f"; and {len(lengths) - 12} more series" if len(lengths) > 12 else ""
        out.append(Note("FORECAST_SEASON", f"{m}: the season found: {'; '.join(said)}{more}" if said else f"{m}: no season found in any series"))
    for m in (c.rsplit("__", 1)[0] for c in columns if c.endswith("__method")):
        j = columns.index(f"{m}__method")
        methods = {tuple((k, r[columns.index(k)]) for k in keys if k != date): r[j] for r in rows if r[j] is not None}
        said = [f"{v}" + (f" for {', '.join(f'{k} {x}' for k, x in s)}" if s else "") for s, v in list(methods.items())[:12]]
        if said:
            more = f"; and {len(methods) - 12} more series" if len(methods) > 12 else ""
            out.append(Note("FORECAST_METHOD", f"{m}: the method chosen: {'; '.join(said)}{more}"))
    owners = dict.fromkeys(c.rsplit("__", 1)[0] for c in columns if c.rsplit("__", 1)[-1] in KNOWN and "__" in c)
    for m in owners:
        at = [(f, columns.index(f"{m}__{f}")) for f in KNOWN if f"{m}__{f}" in columns]
        series: dict[tuple[Any, ...], tuple[Any, ...]] = {}
        for r in rows:
            got = tuple(r[j] for _, j in at)
            if any(v is not None for v in got):
                series.setdefault(tuple((k, r[columns.index(k)]) for k in keys if k != date), got)
        said = [f"{', '.join(f'{f} {v:g}' for (f, _), v in zip(at, got) if v is not None)}"
                + (f" for {', '.join(f'{k} {v}' for k, v in s)}" if s else "") for s, got in list(series.items())[:12]]
        if said:
            more = f"; and {len(series) - 12} more series" if len(series) > 12 else ""
            out.append(Note("FORECAST_FACTORS", f"{m}: the factors chosen: {'; '.join(said)}{more}"))
    return out
