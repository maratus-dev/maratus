"""Loading `facts`: each fact with its dates, intervals and what it is derived from, the same fact dated by its other
dates, and the fact the entity's `present` names."""
from __future__ import annotations

from typing import Any

from .ahead import ahead_of
from .calendars import Calendar
from .changes import changes_of, derived_keys
from .choices import Entities, fact_columns, going_along, linked, of_changes
from .counters import counters_of
from .coverage import gaps_of, grain_of, watermark_true
from .fits import fits_of
from .groups import grouped_fact
from .keys import MODEL_KEYS, _ident, _mapping
from .neighbours import previous_of, previous_per_of, row_number_of, skips_empty_of, ties_of
from .objects import Changes, Entity, Fact, Groups, ModelError
from .pairs import pairs_of
from .row_dates import date_of, dated, dates_of, time_of
from .samples import sample_key
from .sessions import sessions_of
from .survey import surveys_of
from .tables import (
    _changes_watermark,
    _freshness,
    _interval,
    _joins,
    _loaded_at,
    _not_null,
    _unlinked,
    _watermark,
)
from .total_rows import needs_one_of, stored_totals_of
from .undated import _undated
from .versions import versions_of


def _facts(raw: dict[str, Any], tables: dict[str, str | None], sources: dict[str, str], entities: Entities,
           groups: dict[str, Groups], calendar: Calendar) -> dict[str, Fact]:
    """`facts`, in the order the model writes them, then the facts dated by another of their `dates`; a fact's table is
    added to `tables`."""
    facts: dict[str, Fact] = {}
    marked = raw.get("watermark", False)
    if not isinstance(marked, bool):
        raise ModelError("watermark: true reads every fact up to the last day of its own data (a fact's `watermark` says otherwise), or false")
    derived: dict[str, Changes] = {}           # facts of changes: built once the fact they read is
    named: dict[str, dict[str, str]] = {}      # fact -> entity -> the column that names it
    order = list(_mapping(raw.get("facts"), "facts"))
    for name, v in _mapping(raw.get("facts"), "facts").items():
        v = _mapping(v, f"fact {name}", MODEL_KEYS["fact"])
        if v.get("changes") is not None:
            derived[_ident(name, "fact")] = changes_of(name, v, {n: f for n, f in facts.items()})
            v = derived_keys(name, v, derived[name], facts[derived[name].of])
        joins = _joins(v.get("joins"), tables, f"fact {name}")
        if v.get("entity") is not None and entities.entity is None:
            raise ModelError(f"fact {name}: has an entity column, but the model has no `entity`")
        columns = named[name] = of_changes(named[derived[name].of], derived[name].key) if name in derived else fact_columns(name, v, entities)
        if v.get("table", name) in joins:
            raise ModelError(f"fact {name}: joins its own table {v.get('table', name)}")
        needs = v.get("needs_period", False)
        if not (needs is True or needs is False or (isinstance(needs, int) and not isinstance(needs, bool) and needs > 0)):
            raise ModelError(f"fact {name}: needs_period is true (a request reading it gives `period`) or a number of days (and at most that long)")
        table = _ident(v.get("table", name), f"fact {name}: table")
        joins, ent = linked(name, table, joins, columns, entities), columns.get(str(entities.chosen))
        if name in derived and (other := next((f.name for f in facts.values() if f.table == table), None) or (table if table in sources else None)):
            raise ModelError(f"fact {name}: its table is derived and named after it, and {table} is {'the table of fact ' + other if other in facts else 'a role'}; "
                             "give the fact of changes another name")
        src = facts[derived[name].of] if name in derived else grouped_fact(name, v, groups[table], facts) if table in groups else None
        span = _interval(name, v, table)
        if span["interval"] and v.get("date") is not None:
            raise ModelError(f"fact {name}: a fact of intervals has `from` (the day a row starts holding), not `date`")
        if not span["interval"] and v.get("date") is None:      # a fact without a date: its rows are on no day
            _undated(name, v)
        date = date_of(name, v, table, span["interval"])
        ahead = ahead_of(name, v)
        facts[_ident(name, "fact")] = Fact(name, table, date,
                                           ent, joins,
                                           time_of(name, v, table),
                                           needs is not False, None if isinstance(needs, bool) else needs, **span,
                                           previous=previous_of(name, v, table), next=previous_of(name, v, table, "next"),
                                           skips_empty=skips_empty_of(name, v), fits=fits_of(name, v),
                                           ties=ties_of(v.get("ties"), table, "the fact", f"fact {name}"), row_number=row_number_of(name, v),
                                           pairs=pairs_of(name, v, table, tables.get(table)),
                                           counters=counters_of(name, v, table, [n for k in ("previous", "next", "row_number") for n in _mapping(v.get(k), f"fact {name}: {k}")]),
                                           dates=dates_of(name, v, table, span["interval"]),
                                           watermark=_changes_watermark(name, v, src) if src is not None else
                                           _watermark(name, v, table, Fact(name, table, date).start(table), marked and bool(date) and not ahead),
                                           loaded_at=_loaded_at(name, v, table), freshness=_freshness(name, v),
                                           changes=derived.get(name), previous_per=previous_per_of(name, v), unlinked=_unlinked(name, v), ahead=ahead, gaps=gaps_of(name, v),
                                           grain=grain_of(name, v, calendar, entities.entity), latest=watermark_true(v, marked),
                                           not_null=_not_null(name, v), caveat=str(v.get("caveat") or ""), versions=versions_of(name, v), stored_totals=stored_totals_of(name, v), needs_one=needs_one_of(name, v), sessions=sessions_of(name, v), survey=surveys_of(name, v), nobodys="entity" in v and v["entity"] is None, sample_by=sample_key(name, v, ent) if entities.chosen == entities.main else None)
        facts[name] = going_along(facts[name], columns.get(str(entities.main)))
        if name not in derived and table in {f.table for f in facts.values() if f.changes is not None}:
            raise ModelError(f"fact {name}: table {table} is the derived table of a fact of changes; read the database's table by another name")
        tables.setdefault(facts[name].table, None)
    facts = {n: facts[n] for n in order if n in facts}
    facts |= dated(facts)
    return facts


def _check_present(entity: Entity | None, facts: dict[str, Fact]) -> None:
    """`entity: present` names a state fact."""
    if entity is not None and entity.present is not None:
        pf = facts.get(entity.present)
        if pf is None:
            raise ModelError(f"entity: present: {entity.present!r} is not a fact of the model; name a state fact (a fact of intervals with entity): "
                             f"present: subscriptions")
        if not pf.interval or not pf.entity:
            raise ModelError(f"entity: present: fact {pf.name} is not a state fact: it must be a fact of intervals (with `from` and `to`, `last_day` "
                             f"or `until_next`) and have an `entity` column")
