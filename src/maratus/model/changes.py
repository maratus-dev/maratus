"""A fact of changes: a fact of intervals the engine derives from a column of another fact's rows (a product's price
seen on its events, a user's plan on theirs), instead of a change table built upstream. dbt's snapshot with the
`check` strategy writes the same table: a row where the checked columns change, valid until the next one of its key.
The SQL that derives it is in `derived.py`; the rules in SEMANTICS.md, section 10, and docs/design/facts-of-changes.md."""
from __future__ import annotations

from typing import Any

from ..formula import FormulaError, columns_in, dimensions_of, fill, qualify
from .fits import fits_of
from .keys import MODEL_KEYS, _ident, _mapping
from .neighbours import previous_per_of
from .objects import CHANGED_AT, PICKS, Changes, Fact, ModelError
from .tables import _own_table

# the keys a fact of changes takes besides `changes`: the rest (table, date, from, to, until_next, time ...) are the derivation's
CHANGES_FACT_KEYS = ("changes", "joins", "latest_end", "observed_from", "previous", "next", "previous_per", "row_number", "needs_period",
                     "watermark")


def changes_of(name: str, v: dict[str, Any], facts: dict[str, Fact]) -> Changes:
    """`changes: {of: events, key: product_id, value: price, where: "price > 0", pick: max}` of the fact `name`."""
    what = f"fact {name}: changes"
    for k in v:
        if k not in CHANGES_FACT_KEYS:
            raise ModelError(f"fact {name}: `{k}` does not go with `changes`: the engine derives the table, its rows (from the moment a value "
                             f"changes until the key's next change) and its entity (the key, when it is the entity of {v['changes'].get('of') if isinstance(v['changes'], dict) else 'the fact'}); "
                             f"a fact of changes takes {', '.join(CHANGES_FACT_KEYS)}")
    c = _mapping(v["changes"], what, MODEL_KEYS["fact changes"])
    of = c.get("of")
    if of not in facts:
        raise ModelError(f"{what}: of names the fact whose rows carry the values (one of {', '.join(facts) or 'none'}), got {of!r}"
                         + (" (a fact of changes reads a fact written before it)" if isinstance(of, str) else ""))
    src = facts[of]
    if src.interval or src.of is not None:
        raise ModelError(f"{what}: {of} is {'a fact of intervals' if src.interval else 'a fact read by another date'}; the values are read "
                         "on the rows of an ordinary fact, each at its time")
    table = src.table
    key = _ident(c.get("key"), f"{what}: key")
    values = _values(c.get("value"), table, what)
    for n, _ in values:
        if n in (key, CHANGED_AT):
            raise ModelError(f"{what}: value {n}: the name is {'the key' if n == key else 'the column of the moment a row starts'}; give it another name")
    where = c.get("where")
    if where is not None:
        where = _sql(where, table, f"{what}: where", "a condition")
    pick = c.get("pick")
    if pick not in PICKS and not (pick is None and src.ties):
        raise ModelError(f"{what}: pick says which of a key's rows at one moment counts, when they carry different values: max (the greatest "
                         f"values, in the order written, an empty one last), min (the smallest) or avg (the mean of a number); without it the last "
                         f"in the order of those rows, when the fact {of} states one (`ties: event_id` on {of}); got {pick!r}")
    if pick == "avg" and len(values) > 1:
        raise ModelError(f"{what}: pick: avg is the mean of one number at a moment; with several values take max or min (one row's values)")
    return Changes(of, key, values, next((p for p in PICKS if p == pick), None), where)


def _values(value: Any, table: str, what: str) -> tuple[tuple[str, str], ...]:
    """`value: price` (a column of the fact's table), or `value: {category: "split_part(category_code, '.', 1)"}` (names
    for SQL over it); several: a row starts where any of them changes."""
    if isinstance(value, str):
        return ((_ident(value, f"{what}: value (a column, or a mapping of names to SQL)"), value),)
    out = tuple((_ident(n, f"{what}: value"), _sql(sql, table, f"{what}: value {n}", "a value")) for n, sql in _mapping(value, f"{what}: value").items())
    if not out:
        raise ModelError(f"{what}: value names the column (or columns) whose changes start a row: value: price")
    return out


def _sql(text: Any, table: str, what: str, kind: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ModelError(f"{what}: expected {kind}, SQL over the columns of {table}")
    if dimensions_of(text):
        raise ModelError(f"{what}: reads {{{dimensions_of(text)[0]}}}; it reads the columns of {table} only")
    try:
        qualify(text, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    _own_table(text, table, what, "put the column on the fact's table upstream")
    return text.strip()


def derived_keys(name: str, v: dict[str, Any], ch: Changes, src: Fact) -> dict[str, Any]:
    """The keys of the fact of changes as a fact of intervals on its derived table: from the moment a value starts until
    the key's next change, its entity the key when that is the source's entity. Its joins and the values of its previous
    and next rows read the derived columns only."""
    cols = ch.columns
    for jt, column in _mapping(v.get("joins"), f"fact {name}: joins").items():
        if column not in cols:
            raise ModelError(f"fact {name}: joins.{jt}: {column!r} is no column of the derived table ({', '.join(cols)})")
    for k in ("previous", "next"):
        for n, given in _mapping(v.get(k), f"fact {name}: {k}").items():
            sql = given.get("expr") if isinstance(given, dict) else given
            if isinstance(sql, str) and (bad := [x for x in columns_in(sql) if x not in cols]):
                raise ModelError(f"fact {name}: {k}.{n}: {bad[0]} is no column of the derived table ({', '.join(cols)})")
    for n, where in fits_of(name, v):
        if bad := [x for x in columns_in(fill(where, lambda _: "NULL")) if x not in cols]:
            raise ModelError(f"fact {name}: the where of {n}: {bad[0]} is no column of the derived table ({', '.join(cols)})")
    for n, given in _mapping(v.get("row_number"), f"fact {name}: row_number").items():
        columns: Any = given.get("per") if isinstance(given, dict) else given
        if bad := [x for x in (columns if isinstance(columns, list) else [columns]) if x not in cols]:
            raise ModelError(f"fact {name}: row_number.{n}: {bad[0]!r} is no column of the derived table ({', '.join(cols)})")
    if bad := [x for x in previous_per_of(name, v) if x not in cols]:
        raise ModelError(f"fact {name}: previous_per: {bad[0]!r} is no column of the derived table ({', '.join(cols)})")
    entity = ch.key if src.entity == ch.key else None
    return {**v, "from": CHANGED_AT, "until_next": ch.key, "entity": entity}
