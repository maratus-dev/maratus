"""A second reference evaluator, written from SEMANTICS.md and "Measures in SQL" (Hyde and Fremlin 2024).

The paper's evaluation context is a predicate on a table's rows.  Here every answer cell is evaluated by brute
force in Python: the context of the cell (its keys, the request's filters, the measure's modifiers) selects the raw
rows of the fact, and the measure's expression is evaluated over those rows.  The first reference evaluator is
tests/reference/; this file is written apart from it and covers the core of SEMANTICS (sums, counts, distinct
counts, averages and the other base aggregates; formulas; filters and where; filter modifiers; @total, @by, @ignore;
life windows; cohort; shifts; as_of; @share, @delta, @relative_change).  What is outside it raises NotCovered naming it.

    Evaluator(model, con, data=None).answer(request) -> list[tuple]
    Data(model, con)                                  # cached raw rows, as in tests/reference/

The package: one module per topic, `_Query` (query.py) made of a mixin per topic.
"""
from __future__ import annotations

from .answers import _eval_formula_ast, _quantile
from .contexts import (
    _AGGS,
    _ANCHOR,
    _CALENDAR_GRAINS,
    _CUT,
    _LIFE_PATTERNS,
    _RETAIL_GRAINS,
    _SCOPE,
    _SHIFT,
    _Ctx,
    _FilterMod,
    _Inst,
    _InstResult,
    _life,
    _parse_formula,
    _Ref,
    _scan_formula,
)
from .data import Data
from .evaluator import Evaluator, _unsupported
from .expressions import _PLACEHOLDER, _and, _cmp, _date_diff, _eval_sql, _fn, _like, _num, _or, _parse_sql, _prepare_sql, _round, _Sql, _truth
from .periods import _Calendar, _end_of, _move, _parse_span, _period_units, _periods_back, _start_of
from .query import _Query
from .values import Allowed, NotCovered, _add_months, _allowed, _convert_allowed, _days_in_month, _passes, _plain, _to_date

__all__ = [
    "_AGGS",
    "_ANCHOR",
    "_CALENDAR_GRAINS",
    "_CUT",
    "_LIFE_PATTERNS",
    "_PLACEHOLDER",
    "_RETAIL_GRAINS",
    "_SCOPE",
    "_SHIFT",
    "Allowed",
    "Data",
    "Evaluator",
    "NotCovered",
    "_Calendar",
    "_Ctx",
    "_FilterMod",
    "_Inst",
    "_InstResult",
    "_Query",
    "_Ref",
    "_Sql",
    "_add_months",
    "_allowed",
    "_and",
    "_cmp",
    "_convert_allowed",
    "_date_diff",
    "_days_in_month",
    "_end_of",
    "_eval_formula_ast",
    "_eval_sql",
    "_fn",
    "_life",
    "_like",
    "_move",
    "_num",
    "_or",
    "_parse_formula",
    "_parse_span",
    "_parse_sql",
    "_passes",
    "_period_units",
    "_periods_back",
    "_plain",
    "_prepare_sql",
    "_quantile",
    "_round",
    "_scan_formula",
    "_start_of",
    "_to_date",
    "_truth",
    "_unsupported",
]
