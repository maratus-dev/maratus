"""The measures a request writes itself (`formulas`) and `having`: what a formula may hold, and which measures are flags or a payback."""
from __future__ import annotations

import math
import re
from collections.abc import Collection
from dataclasses import replace
from typing import Any

from sqlglot import exp

from .allowed import Allowed, _allowed, _as_days, _flag, _number, _step_or_day
from .calc_words import CALC_WORDS, _calc
from .domain import COPIES, DOMAIN
from .errors import BadFormula, Conflict, QueryError, UnknownMeasure, _measure_words, _suggest
from .formula import REF, WORDS, Formula, FormulaError, is_name, parse_formula, parse_reference, shape, within_keys
from .labels import is_label, label_problem, value_position
from .limits import MAX_DEPTH, MAX_REFERENCES, MAX_TEXT, MAX_TOKENS
from .misread import modifier_in_formula
from .model import IDENT, Measure, Model, ModelError, check_formulas, check_units
from .notes import Note
from .request_filters import filter_names
from .request_query import CHART_ROWS, ESTIMATE, FEW, FORECAST, FRACTION, OTHER, TOTAL
from .request_sort import sort_items

# What a formula of a request may hold: arithmetic and comparisons over measures and numbers. A model's formulas are
# trusted SQL; a request's come from outside, so its SQL is rebuilt by sqlglot from these nodes only.
FORMULA_NODES = (exp.Paren, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Nullif, exp.Coalesce, exp.Greatest, exp.Least,
                 exp.Abs, exp.Round, exp.Case, exp.If, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ, exp.Between, exp.And, exp.Or, exp.Not,
                 exp.Null, exp.Boolean, exp.Literal, exp.Column, exp.Identifier, exp.Pow, exp.Sqrt, exp.Ln, exp.Exp,
                 exp.First, exp.Rank, exp.Anonymous)   # the last three: _calc only
MAX_NESTED = 4       # power, sqrt, ln and exp inside each other: each may write its argument several times (domain.py)


def formula_refused(f: Formula) -> str | None:
    """The first node of a parsed formula a request does not take, as SQL with its references written back; None when
    it takes every node (the rule with_formulas holds it to)."""
    keys = {id(c) for c in within_keys(f.tree)}
    refs = ["@".join([r.name, *r.mods]) for r in f.refs]
    for node in f.tree.walk():
        if (node.comments or not isinstance(node, FORMULA_NODES) or (isinstance(node, exp.Literal) and node.is_string and not _branch(node, f.tree))
                or (isinstance(node, (exp.First, exp.Rank, exp.Anonymous)) and not _calc(node))
                or (isinstance(node, exp.Column) and (node.table or not node.name.startswith(REF)) and id(node) not in keys)):
            return _with_refs(node.sql("duckdb"), refs)
    return None


def _branch(text: exp.Literal, tree: exp.Expr) -> bool:
    """Is a text of a formula a branch of its CASE, short enough to be a literal of every database?"""
    return value_position(text, tree) and text.find_ancestor(exp.Case) is not None and len(str(text.this).encode()) <= MAX_TEXT


def formula_problem(f: Formula, name: str) -> str | None:
    """Why a parsed formula is not one a request takes, in words; None when it takes every node."""
    what = formula_refused(f)
    if what is None:
        return None
    if instead := modifier_in_formula(what):
        return f"formulas.{name}: {what!r} is not allowed{instead}"
    return (f"formulas.{name}: {what!r} is not allowed: a formula is arithmetic and comparisons over measures and numbers, with "
            f"nullif, coalesce, greatest, least, abs, round, power, sqrt, ln, exp, CASE (text only as its branches), BETWEEN, {CALC_WORDS} "
            f"(unknown names are not measures)")


def with_formulas(model: Model, formulas: tuple[tuple[str, str], ...]) -> Model:
    """The model with the request's formulas as derived measures: modifiers on them go down to their measures as on any
    derived measure. A formula is arithmetic over measures (and other formulas of the request) and numbers."""
    if not formulas:
        return model
    taken = {*model.measures, *model.dimensions, *model.modifiers, TOTAL, OTHER, FORECAST, ESTIMATE, FEW, FRACTION, CHART_ROWS}
    names = frozenset([*model.measures, *(n for n, _ in formulas)])
    measures = dict(model.measures)
    refs: dict[str, list[tuple[str, int]]] = {}
    for name, text in formulas:
        if not isinstance(name, str) or not IDENT.fullmatch(name):
            raise BadFormula(f"formulas: {name!r} must be a name: letters, digits and _")
        if name in taken:
            raise BadFormula(f"formulas: {name!r} is already a measure, dimension or modifier of the model: give the formula a new name")
        if not is_name(name):
            raise BadFormula(f"formulas: {name!r} is a word of SQL (as `left`, `order`, `month`): give the formula another name")
        if name.lower() in WORDS:      # forecast(x, 2, holt, ...) would read it as the formula, not as the method
            raise BadFormula(f"formulas: {name!r} is a word of the calculations over the rows ({', '.join(WORDS)}: a method of forecast, "
                             f"zscore's mad, anomaly's above and below, rank's all and all_levels): give the formula another name")
        try:
            tokens, depth = shape(text)
            if tokens > MAX_TOKENS or depth > MAX_DEPTH:
                raise FormulaError(f"at most {MAX_TOKENS:,} names, numbers and signs, and parentheses at most {MAX_DEPTH} deep: this one has "
                                   f"{tokens:,} and {depth}")
            f = parse_formula(text, names)
        except FormulaError as e:
            raise BadFormula(f"formulas.{name}: {e}") from e
        bad = formula_problem(f, name)             # rank(x, category): a key of `by` to rank within, checked when compiled
        if bad is not None:
            raise BadFormula(bad)
        if max((len(_around(n)) for n in f.tree.walk()), default=0) > MAX_NESTED:
            raise BadFormula(f"formulas.{name}: at most {MAX_NESTED} of power, sqrt, ln and exp inside each other")
        measures[name] = Measure(name, f"a formula of the request: {text}", expr=text)
        refs[name] = [(r.name, _writings(f, j)) for j, r in enumerate(f.refs)]
    _written_out(refs)
    try:
        check_formulas(measures, model.modifiers, model.dimensions, [*model.own_keys, *model.calendar.keys], axes=model.axes)
        check_units(measures, [n for n, _ in formulas])
    except ModelError as e:
        raise BadFormula(f"formulas: {str(e).removeprefix('measure ')}") from e
    out = replace(model, measures=measures)
    for name, _ in formulas:
        if (bad := label_problem(out, name)) is not None:
            raise BadFormula(bad)
    return out


def _around(node: exp.Expr) -> list[type[exp.Expr]]:
    """The functions with a domain (domain.py) the node stands inside."""
    out: list[type[exp.Expr]] = []
    while node.parent is not None:
        node = node.parent
        if isinstance(node, DOMAIN):
            out.append(type(node))
    return out


def _writings(f: Formula, j: int) -> int:
    """How many times the statement may write reference j of a parsed formula."""
    return sum(math.prod(COPIES[k] for k in _around(c)) for c in f.tree.find_all(exp.Column) if not c.table and c.name == f"{REF}{j}")


def _written_out(refs: dict[str, list[tuple[str, int]]]) -> None:
    """The formulas of a request with the formulas they name written out: at most MAX_REFERENCES measures read, and
    formulas named at most MAX_DEPTH deep (f2 = f1 + 1, f3 = f2 + 1, ...: the resolver recurses through them).
    f2 = f1 + f1, f3 = f2 + f2, ... doubles at each step: such a request took minutes to compile at 20 steps. A cycle
    is left to check_formulas, which names it."""
    known: dict[str, tuple[int, int]] = {}        # formula -> (measures read written out, formulas deep)

    def written(name: str, path: tuple[str, ...]) -> tuple[int, int]:
        if name not in refs or name in path:
            return 1, 0
        if name not in known:
            if len(path) > MAX_DEPTH:           # the recursion of this walk itself stays shallow
                return 1, len(path)
            inner = [(k, *written(r, (*path, name))) for r, k in refs[name]]
            known[name] = sum(k * n for k, n, _ in inner), 1 + max((d for _, _, d in inner), default=0)
        n, depth = known[name]
        if n > MAX_REFERENCES:
            raise BadFormula(f"formulas.{name}: reads at most {MAX_REFERENCES:,} measures once the formulas it names are written out, not {n:,}")
        if depth > MAX_DEPTH:
            raise BadFormula(f"formulas.{name}: names formulas that name formulas at most {MAX_DEPTH} deep, not {depth}")
        return known[name]
    for name in refs:
        written(name, ())


def unused_names(model: Model, body: dict[str, Any]) -> tuple[str, ...]:
    """The formulas and definitions of a checked request that nothing names: `measures`, `having`, `sort`, `sample.whole.measure`
    and, from them, the formulas they read. They are not in the answer, which says so (UNUSED_NAME)."""
    from .define import names as definition_names  # define.py reads a request's keys through this module: imported when used
    from .define_dimensions import is_dimension
    formulas, define, sample = body.get("formulas") or {}, body.get("define") or {}, body.get("sample")
    if not formulas and not define:
        return ()
    names = frozenset([*model.measures, *formulas, *define])
    sort, whole = body.get("sort"), sample.get("whole") if isinstance(sample, dict) else None
    todo = [*body.get("measures", ()), *(body.get("having") or ()), *([] if sort is None else (x[0] for x in sort_items(sort))),
            *([whole["measure"]] if isinstance(whole, dict) else ())]
    groups = [n for n, d in define.items() if is_dimension(d)]       # values per entity: named in `by` and `filters`, and by the definitions named
    todo += [n for n in (*(body.get("by") or ()), *filter_names(body.get("filters"))) if n in groups]
    used: set[str] = set()
    while todo:
        ref = parse_reference(todo.pop(), names)
        if ref is None or ref.name in used:
            continue
        used.add(ref.name)
        if ref.name in define:
            read = [*definition_names({ref.name: define[ref.name]}), *_per(define[ref.name])]
            todo += read if ref.name in groups else [n for n in read if n in groups]
        if ref.name in formulas:
            todo += ["@".join([r.name, *r.mods]) for r in parse_formula(formulas[ref.name], names).refs]
    return tuple(f"{key}.{n}" for key, made in (("formulas", formulas), ("define", define)) for n in made if n not in used)


def _per(d: dict[str, Any]) -> list[str]:
    per = d.get("per")
    return per if isinstance(per, list) else [per] if isinstance(per, str) else []


def unused_note(unused: tuple[str, ...], groups: Collection[str] = ()) -> Note:
    """`groups`: the names among them of values per entity (`define` with a `period`), which no `measures` can hold."""
    one = len(unused) == 1
    where = "`measures`" if not (own := [n for n in unused if n in groups]) else "`filters` or `by`" if len(own) == len(unused) else f"`measures` ({', '.join(own)} into `filters` or `by`)"
    return Note("UNUSED_NAME", f"{', '.join(unused)} {'is' if one else 'are'} named nowhere: {'it is' if one else 'they are'} not in the answer; "
                               f"put {'it' if one else 'them'} into {where}")


def _with_refs(sql: str, refs: list[str]) -> str:
    """A formula's SQL with its references written back as the request wrote them."""
    return re.sub(rf"{REF}(\d+)", lambda m: refs[int(m[1])], sql)


def _having(model: Model, spec: Any) -> list[tuple[str, Allowed]]:
    """`having`: a measure (requested or not: of the model or of `formulas`, with modifiers) -> a condition on its value in
    the rows of the answer, as SQL's HAVING may name an aggregate the SELECT does not show. A flag (a formula whose value
    is a comparison) is compared with true or false, a payback with a number or a date (a step of life or the first day of
    a period: which one is checked once the breakdown is known), any other measure with numbers."""
    if not isinstance(spec, dict):
        raise QueryError("having: expected a mapping of measure -> condition on its value")
    out = []
    for m, cond in spec.items():
        try:
            ref = parse_reference(m, frozenset(model.measures)) if isinstance(m, str) else None
        except FormulaError:             # not even a name (a quote in it): no measure of that name
            ref = None
        if m in ("or", "and"):
            raise QueryError(f"having: takes measures, and all of them hold; {m!r} is written in a formula that is true or false: `\"formulas\": "
                             "{\"chosen\": \"revenue > 1000 OR orders > 10\"}, \"having\": {\"chosen\": [true]}`")
        if ref is None:
            raise UnknownMeasure(f"having: unknown measure {m!r}", _suggest(str(m), _measure_words(model)))
        if (flag := is_flag(model, ref.name)) and isinstance(cond, dict) and (bad := [k for k in ("between", "gt", "gte", "lt", "lte") if k in cond]):
            raise QueryError(f"having.{m}: a flag is true or false, {bad[0]} does not apply to it")
        if is_payback(model, ref.name):
            out.append((m, _as_days(_allowed(m, cond, "having", _step_or_day))))
        elif is_label(model, ref.name):
            if isinstance(cond, dict) and (bad := [k for k in ("between", "gt", "gte", "lt", "lte") if k in cond]):
                raise QueryError(f"having.{m}: a measure of text is compared by its words, {bad[0]} does not apply to it")
            out.append((m, _allowed(m, cond, "having", _word)))
        else:
            out.append((m, _allowed(m, cond, "having", _flag if flag else _number)))
    return out


def _top(model: Model, name: str) -> exp.Expr | None:
    """The outermost node of a derived measure's formula, through parentheses and through another measure named whole;
    None for a measure that is not a formula."""
    x = model.measures[name]
    if x.agg is not None or x.expr is None:
        return None
    f = parse_formula(x.expr, frozenset(model.measures))
    top = f.tree
    while isinstance(top, exp.Paren):
        top = top.this
    if isinstance(top, exp.Column) and top.name.startswith(REF) and not top.table:    # another measure, whole
        return _top(model, f.refs[int(top.name[len(REF):])].name)
    return top


def _word(d: str, v: Any) -> None:
    if not isinstance(v, str) or len(v) > MAX_TEXT:
        raise QueryError(f"{d}: the measure is text, its condition lists words: not {v!r}")


def no_labels(model: Model, formulas: tuple[tuple[str, str], ...], measures: Any, asked: str) -> None:
    """Refuses `intervals`, `sample`, `approximate` and `chart` beside a requested formula whose value is text."""
    written = {n for n, _ in formulas}
    for m in measures:
        ref = parse_reference(m, frozenset(model.measures)) if written else None
        if ref is not None and ref.name in written and is_label(model, ref.name):
            raise Conflict(f"{asked}: {m} is text, and has no interval or line; leave it out, or ask for the measures its CASE reads")


def is_payback(model: Model, name: str) -> bool:
    """Is the measure a formula that is payback(x, target) whole: its value a step of life or a date, not an amount?"""
    top = _top(model, name)
    return isinstance(top, exp.Anonymous) and (c := _calc(top)) is not None and c.kind == "payback"


FLAGS = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ, exp.Between, exp.And, exp.Or, exp.Not, exp.Boolean)   # a formula's value is true or false


def is_flag(model: Model, name: str) -> bool:
    """Is the measure a flag: a derived measure (a formula of the request) whose value is a comparison, true or false?"""
    x = model.measures[name]
    if x.agg is not None or x.expr is None:
        return False
    f = parse_formula(x.expr, frozenset(model.measures))
    top = f.tree
    while isinstance(top, exp.Paren):
        top = top.this
    if isinstance(top, exp.Column) and top.name.startswith(REF) and not top.table:    # another measure, whole
        return is_flag(model, f.refs[int(top.name[len(REF):])].name)
    return isinstance(top, FLAGS) or (isinstance(top, exp.Anonymous) and (c := _calc(top)) is not None
                                      and (c.kind == "complete" or (c.anomaly is not None and c.anomaly.flag)))
