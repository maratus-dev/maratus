"""Rows of different kinds in one table (docs/design/stored-totals.md): `stored_totals` of a fact, the values of a column whose rows are totals
of its other rows ("All Grades" beside each grade), and `needs_one`, the columns a measure reads one value of (a `measure_name`, a level of
geography). What the keys say, what they refuse, and which dimensions read such a column."""
from __future__ import annotations

from collections.abc import Collection
from typing import Any

from ..formula import columns_in, qualify
from .facts import Fact, StoredTotal, TotalRead
from .keys import MODEL_KEYS, _ident, _mapping
from .objects import Model, ModelError
from .refs import IDENT

Value = str | int | float | bool
# keys of a fact that read a row beside others of its table before any condition, and why each is not built with rows of several kinds
NOT_BUILT = (("from", "the rows of a fact of intervals follow each other"), ("changes", "a fact of changes is a fact of intervals"),
             ("previous", "the previous row may be a total"), ("next", "the next row may be a total"),
             ("row_number", "a row's number would count the totals"), ("counters", "the reading before may be a total's"),
             ("pairs", "a row would make pairs with the totals"), ("sessions", "the totals would make sessions of their own"))


def stored_totals_of(name: str, v: dict[str, Any]) -> tuple[StoredTotal, ...]:
    """`stored_totals: {grade: All Grades, level: {values: [City, District], default: parts}}` of a fact; none without it."""
    if v.get("stored_totals") is None:
        return ()
    _refuse_beside(name, v, "stored_totals")
    out = []
    for column, raw in _mapping(v["stored_totals"], f"fact {name}: stored_totals").items():
        what = f"fact {name}: stored_totals: {column}"
        _ident(column, what)
        _own_kind(name, v, column, what)
        told = _mapping(raw, what, MODEL_KEYS["fact stored total"]) if isinstance(raw, dict) else {"values": raw}
        given = told.get("values")
        values = tuple(given) if isinstance(given, list) else (given,)
        if not values or not all(isinstance(x, (str, int, float)) for x in values) or len(set(map(str, values))) != len(values):
            raise ModelError(f"{what}: the value of {column} in the rows that are totals of the others ({column}: All Grades), or a list of such values, each once")
        default = told.get("default", "total" if len(values) == 1 else "parts")
        if default not in ("total", "parts"):
            raise ModelError(f"{what}: default: total (the total rows, when a request does not name {column}) or parts (the others added up), not {default!r}")
        if default == "total" and len(values) > 1:
            raise ModelError(f"{what}: default: total: {len(values)} values are totals, and which of them holds everything is not said; leave out `default` "
                             "(parts: the other rows added up)")
        read: TotalRead = "total" if default == "total" else "parts"
        out.append(StoredTotal(column, values, read))
    if len({x.column.lower() for x in out}) != len(out):
        raise ModelError(f"fact {name}: stored_totals: a column is named twice")
    return tuple(out)


def needs_one_of(name: str, v: dict[str, Any]) -> tuple[str, ...]:
    """`needs_one: measure_name` (or a list): the columns a measure of the fact reads one value of; none without it."""
    raw = v.get("needs_one")
    if raw is None:
        return ()
    what = f"fact {name}: needs_one"
    _refuse_beside(name, v, "needs_one")
    out = tuple(_ident(c, what) for c in (raw if isinstance(raw, list) else [raw]))
    if not out or len({c.lower() for c in out}) != len(out):
        raise ModelError(f"{what}: a column of the fact's table, or a list of them, each once (needs_one: measure_name)")
    for c in out:
        _own_kind(name, v, c, what)
        if c.lower() in {x.lower() for x in v.get("stored_totals") or ()}:
            raise ModelError(f"{what}: {c} is in `stored_totals` too: that key says which of its rows to read when a request names none, this one refuses such a "
                             "request; keep one of them")
    return out


def _refuse_beside(name: str, v: dict[str, Any], key: str) -> None:
    for other, why in NOT_BUILT:
        if v.get(other) not in (None, False):
            raise ModelError(f"fact {name}: {key}: not built with `{other}` ({why}); drop one of them")


def _own_kind(name: str, v: dict[str, Any], column: str, what: str) -> None:
    """A column that tells kinds of rows apart is not the row's day or its entity."""
    for key in ("date", "entity"):
        if str(v.get(key) or "").lower() == column.lower():
            raise ModelError(f"{what}: {column} is the fact's `{key}`: {'a total is a row of some day' if key == 'date' else 'a total would be an entity of its own'}; "
                             "leave such rows out upstream, or name the column that marks them")


def told_by(model: Model, f: Fact, d: str) -> frozenset[str]:
    """The columns of the fact (in lower case) that tell the dimension's value on its row: those its expression reads, or the one its table is
    joined by. None for a value that is not told by the row alone (a measure's, a state's, a first or last one)."""
    if (dim := model.dimensions.get(d)) is None:
        return frozenset()
    if dim.over:
        return frozenset(c for x in dim.over for c in told_by(model, f, x))
    if dim.measure or dim.state or dim.take or not model.reachable(f, dim):
        return frozenset()
    if not dim.of_facts and (route := model.route(f, dim.table)):
        return frozenset({route[0].column.lower()})
    return frozenset(c.lower() for c in columns_in(dim.sql_on(f)))


def tells(model: Model, f: Fact, d: str, columns: Collection[str]) -> bool:
    """Whether the dimension's value on a row of the fact is told by one of the columns (in lower case)."""
    return not told_by(model, f, d).isdisjoint(columns)


def is_column(model: Model, f: Fact, d: str, column: str) -> bool:
    """Whether the dimension is the fact's column itself: the values of a filter on it are the column's."""
    dim = model.dimensions.get(d)
    if dim is None or dim.over or dim.measure or dim.state or dim.take or dim.bins or not model.reachable(f, dim) or (not dim.of_facts and model.route(f, dim.table)):
        return False
    if dim.codes:               # the column with its codes of missing answers read as empty
        return columns_in(dim.sql_on(f)) == (column,)
    return dim.sql_on(f).lower() == qualify(column, f.table).lower()


def told_apart(model: Model, f: Fact, d: str) -> bool:
    """Whether the groups by the dimension do not add up to the whole by design: the whole is read from rows of its own (`stored_totals`), or
    refused (`needs_one`)."""
    return tells(model, f, d, {*(x.column.lower() for x in f.stored_totals if x.default == "total"), *(c.lower() for c in f.needs_one)})


def check_total_rows(model: Model) -> None:
    """Refuse what reads the rows of a fact without choosing among their kinds."""
    for f in model.facts.values():
        if not (f.stored_totals or f.needs_one) or f.of is not None:
            continue
        what = f"{f.name} holds rows of several kinds (`{'stored_totals' if f.stored_totals else 'needs_one'}`)"
        for x in f.stored_totals:
            if (code := next((v for v in x.values if v in model.missing.get(f.table, {}).get(x.column, ())), None)) is not None:
                raise ModelError(f"fact {f.name}: stored_totals: {x.column}: {code!r} is a code of a missing answer (`missing` of table {f.table}), read as empty: "
                                 "it is one or the other")
        if model.entity is not None and model.source(f.table) == model.source(model.entity.table):
            raise ModelError(f"fact {f.name}: {'stored_totals' if f.stored_totals else 'needs_one'}: its table is the entity's, where a row is an entity, not a total of others")
        if fn := next((x.name for x in model.funnels.values() if x.fact == f.name), None):
            raise ModelError(f"funnel {fn}: {what}, and a funnel over them is not built: a total would meet its steps too")
        if d := next((x.name for x in model.dimensions.values() if x.take_fact == f.name), None):
            raise ModelError(f"dimension {d}: {what}, and a first or last value over them is not built: it might be a total's; read it with a measure (max, min)")
        if r := next((x.name for x in model.rollups.values() if x.fact == f.name), None):
            raise ModelError(f"rollup {r}: {what}, and a rollup of them is not built: read {f.name} from its rows (drop the rollup)")


def plain_columns(model: Model, f: Fact) -> dict[str, str]:
    """The fact's own columns that dimensions show as they are -> such a dimension: where rows of totals nobody declared may stand."""
    out: dict[str, str] = {}
    taken = {*(x.column.lower() for x in f.stored_totals), *(c.lower() for c in f.needs_one), *(str(f.entity or "").lower(),)}
    for d in model.dimensions.values():
        if d.over or d.measure or d.state or d.take or d.bins or d.value_type == "date" or not model.reachable(f, d) or (not d.of_facts and model.route(f, d.table)):
            continue
        sql = d.sql_on(f)
        column = sql if IDENT.fullmatch(sql) else sql.removeprefix(f"{f.table}.")
        if IDENT.fullmatch(column) and column.lower() not in taken:
            out.setdefault(column, d.name)
    return out
