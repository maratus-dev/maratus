"""Codes of missing answers: `tables: {answers: {missing: {spend: [-88, -99]}}}` (docs/design/missing-codes.md).

A column that writes "did not answer" as a value (-88, -99, 'N/A') is read with those values empty wherever the model's SQL reads it: a
measure's `expr` and `where`, a dimension, a funnel's step. So an average leaves them out, a breakdown puts them in the empty group and
`count` of the column is the number of valid answers. The codes are taken out by a CASE whose ELSE is the column, so the empty value has the column's type on every
database (nested NULLIFs would double the text per code on Oracle, where they are written as CASE).
The columns the engine reads by name (a key, a date) have none."""
from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeAlias

from sqlglot import exp

from ..formula import READ, _parse, columns_in, fill, placeholders
from .keys import _ident, _mapping
from .objects import Code, Experiment, ModelError
from .refs import IDENT
from .rewrite import rewritten, with_columns

if TYPE_CHECKING:
    from .objects import Model

Codes: TypeAlias = tuple[Code, ...]


def missing_codes(table: str, v: dict[str, Any]) -> dict[str, Codes]:
    """A table's `missing`: column -> the values of it that mean there is no answer."""
    what = f"table {table}: missing"
    if v.get("table") not in (None, table):
        raise ModelError(f"{what}: {table} is a role of {v['table']}: write it on {v['table']}, its rows are the same")
    out: dict[str, Codes] = {}
    for column, given in _mapping(v["missing"], what).items():
        codes = given if isinstance(given, list) else [given]
        if not codes or not all(_is_code(c) for c in codes):
            raise ModelError(f"{what}.{column}: the values that mean there is no answer, as the column holds them: numbers, texts or dates "
                             f"([-88, -99]), got {given!r}")
        out[_ident(column, what)] = tuple(dict.fromkeys(codes))
    return out


def _is_code(c: Any) -> bool:
    return isinstance(c, (int, str, dt.date)) and not isinstance(c, (bool, dt.datetime)) or isinstance(c, float) and math.isfinite(c)


def literal(c: Code) -> str:
    """The code in the model's SQL."""
    match c:
        case str():
            return "'" + c.replace("'", "''") + "'"
        case dt.date():
            return f"DATE '{c.isoformat()}'"
        case _:
            return repr(c)


def known(column: str, codes: Codes) -> str:
    """SQL: the column, empty where it holds one of the codes."""
    return f"CASE WHEN {column} IN ({', '.join(map(literal, codes))}) THEN NULL ELSE {column} END"


def codes_read(model: Model, text: str | None, table: str) -> dict[str, Codes]:
    """The columns with codes that an SQL text over the table reads, in order of first use."""
    coded = model.missing.get(model.source(table))
    if not coded or not text:
        return {}
    return {c: coded[c] for c in columns_in(fill(text, lambda _: "NULL") if placeholders(text) else text) if c in coded}


def given_a_value(text: str, coded: Collection[str]) -> dict[str, str]:
    """Of the columns `coded` an SQL text reads, those whose empty value the text turns into a value of its own, and how: by the ELSE of a CASE
    that compares the column, or by least() and greatest(), which pass over empty values. Not one the text asks for (`IS NULL`, coalesce)."""
    def column(x: Any) -> str | None:
        return x.name if isinstance(x, exp.Column) and x.name in coded else None

    def plain(x: exp.Expr) -> exp.Expr:        # the column as the model wrote it: `known` stands around it
        given = x.args.get("default") if isinstance(x, exp.Case) and x.this is None else None
        first = x.args["ifs"][0] if given is not None and len(x.args["ifs"]) == 1 else None
        return given if given is not None and first is not None and column(given) and isinstance(first.this, exp.In) and column(first.this.this) == column(given) and isinstance(first.args["true"], exp.Null) else x

    def read(*xs: exp.Expr | None) -> list[str]:
        return [n for x in xs if x is not None for c in x.find_all(exp.Column) if (n := column(c))]
    tree = _parse(fill(text, lambda _: "NULL") if placeholders(text) else text).transform(plain)
    told = {column(x.this) for x in tree.find_all(exp.Is, exp.Coalesce)}
    out = {n: f"{x.sql_name().lower()}()" for x in tree.find_all(exp.Least, exp.Greatest) if len(x.expressions) for n in read(x) if n not in told}
    for x in tree.find_all(exp.Case, exp.If):
        if isinstance(x, exp.If) and isinstance(x.parent, exp.Case):
            continue
        other = x.args.get("default" if isinstance(x, exp.Case) else "false")
        if other is not None and not isinstance(other, exp.Null):
            asked = read(x.this, *(i.this for i in x.args["ifs"])) if isinstance(x, exp.Case) else read(x.this)
            out |= {n: f"ELSE {other.sql(dialect=READ)}" for n in asked if n not in told and n not in out}
    return out


def with_missing(model: Model) -> Model:
    """The model with every column of `missing` read without its codes (rewrite.py says in which SQL), its dimensions that are such a column
    with their `codes`. Refused: codes of a column read by its name, and a comparison with a code, which is true of no row now."""
    if not model.missing:
        return model
    for table, column, role in _named(model):
        if column in model.missing.get(model.source(table), {}):
            raise ModelError(f"table {model.source(table)}: missing.{column}: {column} is {role}, which the engine reads by its name, as it is: "
                             f"make its codes empty upstream{', or write it as SQL (`date: nullif(day, ...)`)' if 'a date' in role else ''}")

    def sql(text: str, table: str) -> str:
        coded = model.missing.get(model.source(table), {})
        _uncompared(model, text, table, coded)
        return _without(text, table, coded)
    dims = {n: replace(d, codes=model.missing.get(model.source(d.table), {}).get(d.expr, ())) if d.table and not d.measure and not d.bins else d
            for n, d in model.dimensions.items()}
    for d in dims.values():
        if listed := [v for v in d.values if v in d.codes]:
            raise ModelError(f"dimension {d.name}: values: {listed[0]!r} is a code of a missing answer (`missing` of table {model.source(d.table)}), "
                             "read as empty: take it out")
    for m in model.modifiers.values():
        for n, a in m.filters:
            if n in dims and (asked := [v for v in (*(a.one_of or ()), *(a.none_of or ())) if v in dims[n].codes]):
                raise ModelError(f"modifier {m.name}: filters.{n}: {code_words(asked[0])}")
    model = replace(model, dimensions=dims)
    for text in [*(x.where for x in model.modifiers.values()), *(d.expr for d in dims.values() if d.over)]:       # they read dimensions only
        _uncompared(model, text or "", "", {})
    return rewritten(model, sql)


def experiment_known(model: Model, x: Experiment) -> Experiment:
    """The experiment, its `where` read without the codes of its table."""
    coded = model.missing.get(model.source(x.table), {})
    for c, role in ((x.entity, "unit"), (x.variant, "variant"), (x.exposed, "date of exposure")):
        if c in coded:
            raise ModelError(f"table {x.table}: missing.{c}: {c} is the {role} of the experiment {x.name}, read as it is: make its codes empty upstream")
    return replace(x, where=x.where and _without(x.where, x.table, coded))


def code_words(value: Code) -> str:
    """What a filter that names a code is told."""
    return f"{value!r} is a code of a missing answer (`missing` of its table), read as empty: write {{\"empty\": true}} for the rows without an answer"


def _without(text: str, table: str, coded: dict[str, Codes]) -> str:
    codes: Callable[[str], str] = lambda column: known(column, coded[column.rsplit(".", 1)[-1].strip('"')])
    return with_columns(text, coded, (table,), codes)


def _uncompared(model: Model, text: str, table: str, coded: dict[str, Codes]) -> None:
    """Refuses `spend = -88`, `{vaccinated} IN (1, -99)`: a code is no value of the column any more, so the comparison would silently hold for
    no row (and its negation, for every other)."""
    marks: dict[str, str] = {}

    def mark(d: str) -> str:
        marks[f"__zph{len(marks)}"] = d
        return f"__zph{len(marks) - 1}"
    if not text or not coded and not any(model.dimensions[d].codes for _, _, d in placeholders(text) if d in model.dimensions):
        return

    def codes(x: exp.Expr) -> Codes:
        if not isinstance(x, exp.Column):
            return ()
        if (d := marks.get(x.name)) is not None:
            return model.dimensions[d].codes if d in model.dimensions else ()
        return coded.get(x.name, ()) if x.table in ("", table) else ()
    for node in _parse(fill(text, mark) if placeholders(text) else text).find_all(exp.EQ, exp.NEQ, exp.In):
        sides = [node.this, *node.expressions] if isinstance(node, exp.In) else [node.this, node.expression]
        values = [_value(x) for x in sides]
        for x in sides:
            if found := [c for c in codes(x) if c in values]:
                raise ModelError(f"{text!r} compares with {found[0]!r}, a code of a missing answer (`missing` of its table): it is read as empty, so no row has it; "
                                 "write IS NULL for the rows without an answer, or leave the comparison out")


def _value(x: exp.Expr) -> Any:
    """The value of a literal, None for anything else."""
    if isinstance(x, exp.Neg) and isinstance(x.this, exp.Literal) and not x.this.is_string:
        return -_number(x.this.name)
    if isinstance(x, exp.Literal):
        return x.name if x.is_string else _number(x.name)
    return None


def _number(text: str) -> int | float:
    return int(text) if text.isdigit() else float(text)


def _named(model: Model) -> Iterator[tuple[str, str, str]]:
    """(table, column, what it is): every column the engine reads by its name, not as SQL of the model."""
    def plain(table: str, columns: Iterable[str | None], role: str) -> Iterator[tuple[str, str, str]]:
        yield from ((table, c, role) for c in columns if c and IDENT.fullmatch(c))
    for t, key in model.tables.items():
        yield from plain(t, [key], "the key of the table")
        yield from plain(t, model.joins.get(t, {}).values(), "a key it joins another table by")
        yield from plain(t, [model.bridge_weights.get(t)], "the weight of a bridge")
    for h in model.hierarchies.values():
        yield from plain(h.table, [h.key, h.parent], "a key of a hierarchy")
    if (ent := model.entity) is not None:
        yield from plain(ent.table, [ent.key, ent.hash], "the entity's key")
        yield from plain(ent.table, [ent.anchor, *ent.anchors.values()], "the date an entity's life starts")
    for g in model.groups.values():
        yield from plain(model.facts[g.of].table, g.read, f"a key of the table of groups {g.table}")
    for f in model.facts.values():
        yield from plain(f.table, [f.date, f.time, *(c for _, c in f.dates)], f"a date of the fact {f.name}")
        yield from plain(f.table, [f.entity, *f.previous_per, *(s.per for s in f.sessions), f.end if f.until == "until_next" else None, *f.joins.values(), *(k for _, keys in f.row_number for k in keys)], f"a key of the fact {f.name}")
        if f.versions is not None:
            yield from plain(f.table, [*f.versions.version, *f.versions.per, *f.versions.lines], f"a column of the versions of the fact {f.name}")
        if f.changes is not None:
            yield from plain(model.facts[f.changes.of].table, [f.changes.key], f"the key of the fact {f.name}")
