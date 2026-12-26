"""Life windows and cohorts across the log (docs/design/drafts.md, "Life windows and cohorts"): the entity and its
anchors read from the queries' life windows, the checks that a query's life window is the model's (its fact's date,
the entity's row, no row before the anchor when the query has no lower bound), the cohort keys and bounds of a query,
and the modifier of each life window (`@D7`, `@life(7, 13)`, `@anchor(signup)`)."""
from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from ..model.refs import Grain
from .anchors import Life
from .exprs import Col
from .names import ident
from .parse import Cond, Key, Query

if TYPE_CHECKING:
    from .mine import _Miner


def life(q: Query) -> Life | None:
    """The life window of the query's measures that have one (one anchor per query)."""
    found = [x for o in q.outs for x in o.lives if x is not None]
    return found[0] if found else None


def entity(m: _Miner) -> bool:
    """The entity read from the life windows: the table of their anchors, its key the column the fact joins it by, its
    anchor the date most used, the other dates its `anchors`. False when no query has a life window."""
    tables: Counter[tuple[str, str]] = Counter()
    anchors: Counter[str] = Counter()
    for q in m.qs:
        x = life(q)
        if x is None:
            continue
        edge = next((e for e in q.edges if e.many.table == q.fact and e.one.table == x.anchor.table), None)
        if edge is not None:
            tables[(x.anchor.table, edge.one.name)] += 1
    if not tables:
        return False
    (table, key), n = min(tables.items(), key=lambda kv: (-kv[1], kv[0]))
    for q in m.qs:
        x = life(q)
        if x is not None and x.anchor.table == table:
            anchors[x.anchor.name] += 1
    anchor = m._most(table, anchors)
    m.plan.entity = {"table": table, "key": key, "anchor": anchor}
    others = sorted(a for a in anchors if a != anchor)
    if others:
        m.plan.entity["anchors"] = {_anchor_name(a, m): a for a in others}
    m.plan.entity_why = (f"the life windows of {n} quer{'y' if n == 1 else 'ies'} count days from a date of {table}, which the facts join by "
                         f"{key}; its lives start on {anchor}, the date they count from most" +
                         (f"; the others are its anchors ({', '.join(others)})" if others else ""))
    return True


def _anchor_name(column: str, m: _Miner) -> str:
    base = ident(column.removesuffix("_date").removesuffix("_at").removesuffix("_on"), "anchor")
    return m.names.give(base, ident(column, "anchor"))


def anchor_of(m: _Miner, column: str) -> str | None:
    """The name of `anchors` a column is, None for the entity's own anchor."""
    e = m.plan.entity or {}
    if column == e.get("anchor"):
        return None
    return next((n for n, c in (e.get("anchors") or {}).items() if c == column), None)


def modifier(m: _Miner, x: Life | None) -> str:
    """The modifiers of a life window: `@D7`, `@life(7, 13)@anchor(signup)`; '' for none."""
    if x is None:
        return ""
    name = anchor_of(m, x.anchor.name)
    return f"@{x.modifier()}" + (f"@anchor({name})" if name else "")


def check(m: _Miner) -> None:
    """A query whose life window is not the model's is not read, with the reason."""
    kept = []
    for q in m.qs:
        why = _why_not(m, q)
        if why is None:
            kept.append(q)
        else:
            m.plan.unread.append((q.entry, why))
    m.qs = kept


def _why_not(m: _Miner, q: Query) -> str | None:
    x = life(q)
    if x is None:
        return None
    lives = {y for o in q.outs for y in o.lives if y is not None}
    if len({(y.anchor, y.date) for y in lives}) > 1:
        return "life windows from two dates in one query (one anchor per request)"
    e = m.plan.entity
    if e is None or x.anchor.table != e["table"] or (x.anchor.name != e["anchor"] and x.anchor.name not in (e.get("anchors") or {}).values()):
        return f"a life window from {x.anchor.sql()}, which is no anchor of the entity ({e['table'] if e else 'none'})"
    edge = next((g for g in q.edges if g.many.table == q.fact and g.one.table == x.anchor.table and g.one.name == e["key"]), None)
    if edge is None:
        return f"a life window from {x.anchor.sql()}, whose table the query does not join by the entity's key {e['key']}"
    if x.date != Col(q.fact, m._date(q)):
        return f"a life window counted to {x.date.sql()}, which is not the date of the fact {q.fact} ({m._date(q)})"
    if any(c.bound is not None and c.bound.col == x.date for c in q.conds):
        return (f"a period of {x.date.sql()} next to a life window: the request's period picks cohort days there; "
                f"the draft does not read a cut of the rows' own days into it")
    for y in lives:
        if y.lo is None:
            n = m.db.before(q.fact, x.date.name, edge.many.name, e["table"], e["key"], x.anchor.name)
            if n:
                return (f"a life window without a first day: the query counts the {n:,} row{'s' if n > 1 else ''} of {q.fact} before "
                        f"{x.anchor.sql()}, which a life window (from day 0, the anchor's day) leaves out")
        elif y.lo < 0:
            return f"a life window from {-y.lo} days before {x.anchor.sql()}: a life starts on its anchor"
    if edge.many.name != e["key"]:
        m.plan.entity_columns[q.fact] = edge.many.name
    return None


def normal(x: Life | None) -> Life | None:
    """A life window with an open first day read as from day 0 (no row comes before the anchor: checked)."""
    return x if x is None or x.lo is not None else Life(x.anchor, x.date, 0, x.hi)


def cohort(m: _Miner, q: Query, k: Key) -> Grain | None:
    """The grain of a cohort key: a calendar grain of the anchor of the query's life window."""
    x = life(q)
    if x is None or k.grain is None or k.table != x.anchor.table or k.column != x.anchor.name:
        return None
    return k.grain


def is_cohort(m: _Miner, q: Query, c: Cond) -> bool:
    """A condition the request holds as its cohort: a bound of whole days of the anchor; or the anchor not empty, which
    every measure with a life window, and every one by a cohort key, holds already."""
    x = life(q)
    if x is None:
        return False
    if c.bound is not None and c.bound.col == x.anchor:
        return True
    implied = all(o.lives and all(y is not None for y in o.lives) for o in q.outs) or any(cohort(m, q, k) for k in q.keys)
    return implied and c.columns == (x.anchor,) and c.sql == f"NOT {x.anchor.sql()} IS NULL"
