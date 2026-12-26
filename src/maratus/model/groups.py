"""A table of groups (`groups:` on an entry of `tables`): a table the engine derives from the rows of a fact, one row per
value of a key (an incident of its log, an order of its clicks, a customer of the purchases), instead of a table built
upstream. LookML's native derived table is the same thing. The SQL that derives it is in `derived_groups.py`; the rules
in SEMANTICS.md, section 1, and docs/design/tables-of-groups.md."""
from __future__ import annotations

from typing import Any

from ..formula import FormulaError, columns_in, dimensions_of, qualify
from .joined import JOINED
from .keys import MODEL_KEYS, _ident, _key_column, _mapping
from .neighbours import ORDER
from .objects import GROUP_AGGS, TAKEN, Fact, GroupColumn, Groups, ModelError
from .tables import _own_table

# what a table of groups cannot have: the engine makes its rows and its key
NOT_ON_GROUPS = ("bridge", "table", "source", "hierarchy", "zoned", "sql")
# what a fact on a table of groups takes from the fact its groups are made of
FROM_SOURCE = ("watermark", "loaded_at", "freshness", "source", "sample_by")


def groups_of(name: str, v: dict[str, Any]) -> Groups:
    """`groups: {of: events, per: number, order: [version, at], columns: {opened: {agg: min, expr: at}, state: {agg: last}}}`
    of the table `name`: its shape; what it says of the fact is checked once the facts are read (check_groups)."""
    what = f"table {name}: groups"
    if given := next((k for k in NOT_ON_GROUPS if v.get(k) is not None), None):
        raise ModelError(f"table {name}: `{given}` does not go with `groups`: the engine derives the table, a row per value of `groups.per`; "
                         "it takes key, joins and orphans besides")
    g = _mapping(v["groups"], what, MODEL_KEYS["table groups"])
    of = g.get("of")
    if not isinstance(of, str):
        raise ModelError(f"{what}: of names the fact whose rows are grouped, got {of!r}")
    given = g.get("per")
    items = given if isinstance(given, list) else [given]
    if not items or len(set(map(str, items))) != len(items):
        raise ModelError(f"{what}: per names the column of the fact's table a row is made per value of, or a list of distinct columns, got {given!r}")
    read = tuple(_key_column(c, f"{what}: per") for c in items)
    per = tuple(c.removeprefix(JOINED) for c in read)           # a value read through a join is named as its dimension
    if v.get("key") is not None and (len(per) > 1 or v["key"] != per[0]):
        raise ModelError(f"table {name}: key: a table of groups has one row per value of `groups.per`" +
                         (f", so its key is {per[0]}: leave `key` out" if len(per) == 1 else f" ({', '.join(per)} together): nothing joins to it by one column"))
    columns = tuple(_column(n, c, f"{what}: columns.{n}") for n, c in _mapping(g.get("columns"), f"{what}: columns").items())
    if clash := next((c.name for c in columns if c.name in per), None):
        raise ModelError(f"{what}: columns.{clash}: the name is a column of `per`; give the value another name")
    where = g.get("where")
    if where is not None and (not isinstance(where, str) or not where.strip()):
        raise ModelError(f"{what}: where is a condition on the fact's rows, those that are grouped (state <> 'Draft'), got {where!r}")
    return Groups(name, of, per, read, columns, None if where is None else where.strip(), _order(g.get("order"), what))


def _column(name: Any, value: Any, what: str) -> GroupColumn:
    c = _mapping(value, what, MODEL_KEYS["table groups column"])
    _ident(name, what)
    agg = next((a for a in GROUP_AGGS if a == c.get("agg")), None)
    if agg is None:
        raise ModelError(f"{what}: agg is one of {', '.join(GROUP_AGGS)}, got {c.get('agg')!r}"
                         + (" (an average is a sum and a count: divide them in a dimension's expr)" if c.get("agg") == "avg" else ""))
    for k in ("expr", "where"):
        if c.get(k) is not None and (not isinstance(c[k], str) or not c[k].strip()):
            raise ModelError(f"{what}: {k} is SQL over the columns of the fact's table, got {c[k]!r}")
    if agg == "end" and c.get("expr") is not None:
        raise ModelError(f"{what}: agg: end takes no expr: it is when the group's rows end, the `to` or `last_day` of the fact")
    expr = c["expr"].strip() if c.get("expr") is not None else None if agg in ("count", "end") else str(name)
    if "skip_empty" in c and agg not in TAKEN:
        raise ModelError(f"{what}: skip_empty goes with first and last, which take the value of one row; {agg} leaves empty values out")
    if not isinstance(skip := c.get("skip_empty", True), bool):
        raise ModelError(f"{what}: skip_empty is true (the {agg} row that has a value) or false (the {agg} row, whatever it holds), got {skip!r}")
    return GroupColumn(str(name), agg, expr, c["where"].strip() if c.get("where") is not None else None, skip)


def _order(value: Any, what: str) -> tuple[tuple[str, bool], ...]:
    items = [] if value is None else [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(x, str) and x.strip() for x in items):
        raise ModelError(f"{what}: order is a column of the fact's table (or SQL on a row), or a list of them, each maybe followed by desc: "
                         f"[version, changed_at]; got {value!r}")
    found = [m for x in items if (m := ORDER.fullmatch(x)) is not None]
    return tuple((m[1], (m[2] or "").lower() == "desc") for m in found)


def grouped_fact(name: str, v: dict[str, Any], g: Groups, facts: dict[str, Fact]) -> Fact:
    """The fact the rows of the table of groups `g` are made of, for a fact `name` on that table: written before it, so
    that no table is made of itself. What the source says of its rows (its last day of data) is not said again."""
    src = facts.get(g.of)
    if src is None:
        raise ModelError(f"fact {name}: its table {g.table} is made of the rows of the fact {g.of}, which must be written before it")
    if given := next((k for k in FROM_SOURCE if v.get(k) is not None), None):
        raise ModelError(f"fact {name}: `{given}` does not go with a table of groups: its rows are made of those of the fact {g.of}; say it there")
    return src


def check_groups(groups: dict[str, Groups], facts: dict[str, Fact]) -> None:
    """What each table of groups reads: an ordinary fact of the model, SQL over the columns of its table."""
    for g in groups.values():
        what = f"table {g.table}: groups"
        src = facts.get(g.of)
        if src is None or src.of is not None:
            raise ModelError(f"{what}: of names the fact whose rows are grouped (one of {', '.join(f.name for f in facts.values() if f.of is None)}), got {g.of!r}")
        if src.changes is not None:
            raise ModelError(f"{what}: {g.of} is a fact of changes, whose rows the engine makes; group the rows of {src.changes.of}, the fact it is made of")
        _check_ends(g, src, what)
        if src.versions is not None:
            raise ModelError(f"{what}: {g.of} holds several versions of a record (`versions`), and groups of them are not built: they would be made of every version")
        if src.stored_totals or src.needs_one:
            raise ModelError(f"{what}: {g.of} holds rows of several kinds (`{'stored_totals' if src.stored_totals else 'needs_one'}`), and groups of them are not built: a "
                             "total would be grouped with its parts; leave the totals out upstream")
        if src.table == g.table:
            raise ModelError(f"{what}: the fact {g.of} is on the table {g.table} itself; name the fact whose rows it is made of")
        if not src.date and not g.order and (c := next((c for c in g.columns if c.agg in TAKEN), None)):
            raise ModelError(f"{what}: columns.{c.name}: the {c.agg} row is by the date, and the fact {g.of} has none; give `order`")
        for part, sql in (*((f"columns.{c.name}: {k}", x) for c in g.columns for k, x in (("expr", c.expr), ("where", c.where))),
                          ("where", g.where), *(("order", x) for x, _ in g.order)):
            if sql is not None:
                _own(sql, src.table, f"{what}: {part}")
                if after := next((n for n in (*dict(src.next), *(p.name for p in src.pairs)) if n in columns_in(sql)), None):
                    raise ModelError(f"{what}: {part}: reads {after}, a value of rows that come after (`{'next' if after in dict(src.next) else 'pairs'}` of {g.of}); groups read the values of the row before "
                                     "and the numbers of the rows")


def _check_ends(g: Groups, src: Fact, what: str) -> None:
    """`agg: end` reads the end the fact's rows have themselves; a greatest or last value of that column would pass over the rows still open."""
    ends = src.end is not None and src.until in ("to", "last_day")
    for c in g.columns:
        if c.agg == "end" and (not ends or src.latest_end):
            why = (f"{g.of} has a `latest_end`, which is not read here: put the earlier of the two into `{src.until}`" if ends else
                   f"the rows of {g.of} have no end of their own; it is of a fact of intervals with `to` or `last_day`")
            raise ModelError(f"{what}: columns.{c.name}: agg: end is when the last of the group's rows ends, and {why}")
        if ends and c.agg in ("max", "last") and c.expr is not None and c.expr.lower() == str(src.end).lower():
            raise ModelError(f"{what}: columns.{c.name}: agg: {c.agg} of {c.expr}, the end of a row of {g.of}, passes over a row that is still open"
                             f"{'' if c.agg == 'max' else ' and is not the latest when one row lies inside another'}: agg: end is when all of the group's rows have ended")


def _own(sql: str, table: str, what: str) -> None:
    if read := dimensions_of(sql):
        raise ModelError(f"{what}: reads {{{read[0]}}}; it reads the columns of {table} only. For a column of a table joined to it, "
                         "make a fact on a table given by SQL that joins the two, `sql: SELECT ... FROM {orders} JOIN {plans} ...`, and group its rows")
    try:
        qualify(sql, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    _own_table(sql, table, what, "put the column on the fact's table upstream")
