"""A model checked against the real tables.

Loading a model checks it against itself; this checks it against a database. Problems make answers wrong or queries
fail: a table that cannot be read, a column the model reads that is not there, an expression the database cannot bind,
a key that repeats (every fact row joined to it would be counted more than once). Notes are facts about the data the
answers depend on: fact rows whose key has no row in the joined table form the empty group of its dimensions, rows
of an unknown entity belong to no cohort, rows without an entity are ranked by no trim (how many), a fact
that declares no entity though its table has a column that names it is counted by its rows' own dates (undeclared.py), a row of intervals that ends before it starts holds on no day, and rows of a
`until_next` key that start at the same moment hold in an order the data does not give. A hint is a note too: a distinct
count of a state whose value never has two rows in force at once is the same number as a count, which is faster.
With rollups, the notes also say which rollups the saved requests and controls read, and why the others are not read.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .binds import Binds, fault
from .by_clocks import forms
from .data_profile import tables_read
from .dialect import DuckDB
from .features_saved import Body, saved_body, saved_dates
from .formula import dimensions_of, qualify
from .hierarchy_checks import faults_sql, read_faults, said
from .join_types import WRITINGS, Converted, column_types, conversions, repeats_sql
from .model import Dimension, Entity, Fact, Model, Saved
from .model.joined import as_written
from .model.zones import UTC, utc_time
from .profile_catalog import read_catalog
from .profile_checks import ends_early_sql, overlaps_sql
from .repeated_sums import RepeatedSum, columns_by, per_key
from .repeated_sums import candidates as summing
from .request import Compiled, RollupUse
from .row_order import neighbours_t, order_t
from .sqltree import duckdb_text
from .totals_likely import candidates, judged, likely_sql, unmatched_sql
from .undeclared import undeclared
from .version_rows import several_said, several_sql


@dataclass(frozen=True, slots=True)
class Report:
    problems: tuple[str, ...]
    notes: tuple[str, ...]

    def __post_init__(self) -> None:
        for part in ("problems", "notes"):
            object.__setattr__(self, part, tuple(map(as_written, getattr(self, part))))

    @property
    def ok(self) -> bool:
        return not self.problems

    def __str__(self) -> str:
        lines = [f"problem: {p}" for p in self.problems] + [f"note: {n}" for n in self.notes]
        return "\n".join(lines) or "the model agrees with the tables"


def _converted(model: Model, rows: Callable[[str], list[Any]], rel: Callable[[str], str], dialect: DuckDB) -> list[Converted]:
    """The columns whose values the model's joins convert, by the types the database gives them (join_types.py)."""
    _, names = tables_read(model, rel)
    types = read_catalog(dialect.name, sorted(set(names.values())), rows).columns or {}
    known = {(t, c): x for t, n in names.items() for c, x in types.get(n, {}).items()}
    return conversions(model, column_types(model, known, rel, rows, dialect.name), dialect.name)


def check_model(model: Model, rows: Callable[[str], list[Any]], rel: Callable[[str], str], finish: Callable[[str], str], dialect: DuckDB | None = None) -> Report:
    """`rows` runs a statement and returns its rows; `rel` is what stands in FROM for a model table; `finish` translates
    a statement written in DuckDB's SQL to the database's, `dialect`."""
    problems: list[str] = []
    notes: list[str] = []

    def error(sql: str) -> str | None:
        return fault(lambda: rows(finish(sql)))

    def number(sql: str) -> int:
        return int(rows(finish(sql))[0][0] or 0)

    # 1. every table can be read and has the columns the model reads in it; 2. its expressions and dates bind (binds.py)
    ent = model.entity
    bound = Binds(model, rel, error, (dialect or DuckDB()).name)
    readable, missing, fine = bound.readable, bound.missing, bound.fine
    problems += [m.text for m in bound.misfits]

    # 3. keys are unique; references find their rows
    seen = set()
    keys = [*model.tables.items(), *([(ent.table, ent.key)] if ent else [])]
    for t, key in keys:
        if not key or t not in readable or (rel(t), key) in seen or t in model.bridges:     # a bridge has several rows per key
            continue
        seen.add((rel(t), key))
        if (repeats := number(f"SELECT count({key}) - count(DISTINCT {key}) FROM {rel(t)}")) > 0:
            problems.append(f"table {t}: {repeats:,} {'row repeats' if repeats == 1 else 'rows repeat'} a value of the key {key}; "
                            "an engine that has read its data profile reads the table one row per key, a column on which the rows of a key differ empty; a statement "
                            "compiled without one counts every fact row joined to such a value once per repeat")
    for both in _converted(model, rows, rel, dialect or DuckDB()):
        if both.table in readable and (both.table, both.column) not in missing and (twice := number(repeats_sql(both, rel))) > 0:
            who = f"its join with {'.'.join(both.side)} compares" if both.side else "the columns that name the entity compare"
            problems.append(f"table {both.table}: {twice:,} of the values of {both.column} {'is' if twice == 1 else 'are'} another's as {who} them, converted to {both.type}"
                            f"{WRITINGS if both.text else ''}; keep the two sides of a join in one type")
    for t, weight in model.bridge_weights.items():
        key = model.tables.get(t)
        if not key or t not in readable or (t, weight) in missing:
            continue
        bad = number(f"SELECT count(*) FROM (SELECT {key} AS __k, sum(CAST({weight} AS DOUBLE)) AS __s, count(*) AS __c, count({weight}) AS __n "
                     f"FROM {rel(t)} AS __b GROUP BY {key}) AS __g WHERE __c <> __n OR abs(__s - 1) > 0.000001")
        if bad:
            problems.append(f"table {t}: the weights in {weight} of {bad:,} {'key do' if bad == 1 else 'keys do'} not add up to 1 "
                            f"(within 1e-6); a row split by them gives its members more or less than the whole")

    for t, h in model.hierarchies.items():
        if t not in readable:
            continue
        found = read_faults(h, rows(finish(faults_sql(h, rel, dialect or DuckDB()))))
        problems += [f"table {t}: hierarchy: {said(t, h, f, n)}" for f, n in found if n and f != "missing"]
        notes += [f"table {t}: hierarchy: {said(t, h, f, n)}" for f, n in found if n and f == "missing"]

    if ent and ent.hash and ent.table in readable and not {(ent.table, ent.hash), (ent.table, ent.key)} & missing:
        wrong = number(f"SELECT count(*) FROM {rel(ent.table)} WHERE {ent.key} IS NOT NULL AND ({ent.hash} IS NULL OR {ent.hash} <> "
                       f"substr(md5(CAST({ent.key} AS VARCHAR)), 1, 8))")
        if wrong:
            problems.append(f"entity: hash: {wrong:,} rows of {ent.table} have a {ent.hash} other than substr(md5(CAST({ent.key} AS VARCHAR)), 1, 8): "
                            f"a sampled request reads other entities than on the key's md5, or none; fill the column again")

    def orphans(table: str, column: str, target: str, what: str) -> None:
        key = model.tables.get(target) or (ent.key if ent and target == ent.table else None)
        if (not key or table not in readable or target not in readable or (table, column) in missing
                or (target in model.bridges and target not in model.hierarchies)):         # no row in a bridge: no value, as meant
            return
        count = number(f"SELECT count(*) FROM {rel(table)} AS a LEFT JOIN {rel(target)} AS b ON b.{key} = a.{column} "
                       f"WHERE a.{column} IS NOT NULL AND b.{key} IS NULL")
        if count:
            notes.append(f"{what}: {count:,} rows have a {column} with no row in {target}; {_consequence(target, ent)}")

    trims = [m.name for m in model.modifiers.values() if m.kind in ("trim", "cap") and m.per is None]
    for f in [f for f in model.facts.values() if not f.of]:
        if (v := f.versions) and f.table in readable and not any((f.table, c) in missing for c in v.columns) and (several := number(several_sql(f, rel(f.table)))):
            problems.append(f"fact {f.name}: {several_said(f, several)}")
        for c in f.not_null:
            if f.table in readable and (f.table, c) not in missing and (empty := number(f"SELECT count(*) FROM {rel(f.table)} WHERE {c} IS NULL")):
                problems.append(f"fact {f.name}: {empty:,} {'row has' if empty == 1 else 'rows have'} no {c}, which `not_null` says is never empty: "
                                f"no trim ranks them and no note says so; take it off `not_null`, or give them one upstream")
        for kept in f.stored_totals:
            if kept.default == "total" and f.table in readable and (f.table, kept.column) not in missing and (days := number(unmatched_sql(f, rel(f.table), kept))):
                notes.append(f"fact {f.name}: stored_totals: {kept.column}: " + (f"{days:,} {'day has' if days == 1 else 'days have'} rows and no" if f.date else "there is no")
                             + f" row of '{kept.values[0]}': a measure that does not name {kept.column} reads nothing there; default: parts adds the others up")
        if f.table in readable and (likely := undeclared(model, f, lambda c, t=f.table: error(f"SELECT {t}.{c} FROM {rel(t)} AS {t} WHERE 1 = 0") is None)):      # type: ignore[misc]
            notes.append(likely)
        if f.entity and ent and f.table != ent.table:
            orphans(f.table, f.entity, ent.table, f"fact {f.name}")
        readable_entity = f.entity and ent and f.table != ent.table and f.table in readable and (f.table, f.entity) not in missing
        if trims and readable_entity and f.entity not in f.not_null and (guests := number(f"SELECT count(*) FROM {rel(f.table)} WHERE {f.entity} IS NULL")):   # NOT_RANKED
            total = number(f"SELECT count(*) FROM {rel(f.table)}")
            notes.append(f"fact {f.name}: {guests:,} rows ({guests / total:.1%}) have no {f.entity}; no trim ranks them ({', '.join(trims)}): "
                         f"a trim keeps them whole, or leaves them out with `unranked: drop`")
        for jt, c in f.joins.items():
            orphans(f.table, c, jt, f"fact {f.name}")
    for f, column, shown in candidates(model):
        if f.table in readable and (f.table, column) not in missing:
            sql = likely_sql(model, f, rel(f.table), column)
            if error(sql) is None and (held := judged(model, f, column, shown, rows(finish(sql))[0])) is not None:      # an error: not a column of text
                notes.append(f"fact {f.name}: {held.said}: a measure that does not name {column} adds them up; stored_totals: {{{column}: {held.value}}} says which to read")
    _, names = tables_read(model, rel)
    listed = read_catalog((dialect or DuckDB()).name, sorted(set(names.values())), rows).columns
    for f in summing(model):                   # a sum over a value that is one per key of several rows: the freight of an order on its lines
        if f.table in readable and not any(t == f.table for t, _ in missing):
            told: list[RepeatedSum] = []           # a value that does not bind is told above
            fault(lambda f=f, told=told: told.extend(per_key(model, f, rel(f.table), columns_by(listed, names.get(f.table)), lambda sql: rows(finish(sql)))))       # type: ignore[misc]
            notes += [f"fact {f.name}: {x.said}. {x.cure}" for x in told]
    for t, js in model.joins.items():
        for jt, c in js.items():
            orphans(t, c, jt, "the entity" if ent and t == ent.table else f"table {t}")

    # 4. rows of intervals that end before they start, and rows of an `until_next` key that start at the same moment
    for f in model.facts.values():
        if not f.interval or f.table not in readable or not fine(f.table, f.date, f.end):
            continue
        t, start = f.table, f.start(f.table)
        if f.until in ("to", "last_day") and f.end:
            if count := number(ends_early_sql(f, rel(t))):
                notes.append(f"fact {f.name}: {count:,} rows end before they start ({f.until} before from); they hold on no day "
                             f"and end on the day they start")
        elif f.until == "until_next" and f.end:
            moment = ", ".join([f"{t}.{f.end}", *(duckdb_text(o.this) for o in order_t(f, t))])
            count = number(f"SELECT sum(n) FROM (SELECT count(*) AS n FROM {rel(t)} AS {t} WHERE {start} IS NOT NULL "
                           f"GROUP BY {moment} HAVING count(*) > 1) AS d")
            if count:
                notes.append(f"fact {f.name}: {count:,} rows start at the same moment as another row of the same {f.end}; which of them "
                             f"holds after that moment is not defined (the others hold for no time): "
                             f"{'a finer `time`' if f.time else 'a `time` column'}, or `ties`, would order them")
    for f in model.facts.values():         # the rows of a key in their order: those at the same moment have none
        if f.of or f.table not in readable or not fine(f.table, f.date, *f.sequence, *(c for _, keys in f.row_number for c in keys), *(sql for _, sql in f.along), *(x for p in f.pairs for x in (p.where, p.expr))):
            continue
        beside = "; ".join(f"{word}: " + ", ".join(n for n, _ in refs) for word, refs in (("previous", f.previous), ("next", f.next), ("counters", tuple((c.name, c.of) for c in f.counters))) if refs)
        ordered = [(f.sequence, f"which of them is the previous row of the other ({beside}) is not defined")] if f.along and f.sequence else []
        ft = f.table
        for columns, unsaid in [*ordered, *((keys, f"which of them has the lower {n} is not defined") for n, keys in f.row_number)]:
            moment = ", ".join([*(f"{ft}.{k}" for k in columns), *(duckdb_text(o.this) for o in neighbours_t(f, ft))])
            count = number(f"SELECT sum(n) FROM (SELECT count(*) AS n FROM {rel(ft)} AS {ft} WHERE {' AND '.join(f'{ft}.{k} IS NOT NULL' for k in columns)} "
                           f"GROUP BY {moment} HAVING count(*) > 1) AS d")
            if count:
                notes.append(f"fact {f.name}: {count:,} rows are at the same moment as another row of the same {', '.join(columns)}; {unsaid}: "
                             f"{'a finer `time`' if f.time else 'a `time` column'}, or `ties`, would order them")
    notes += [said for _, said in forms(model)]
    # 5. a distinct count of a state whose value never has two rows in force at once: a count is the same number, faster
    seen_spans: dict[tuple[str, str, bool], int] = {}
    for m in model.measures.values():
        fact = model.facts.get(str(m.fact)) if m.base else None
        if (fact is None or not fact.interval or m.agg != "count_distinct" or m.on not in ("closing", "opening", "each_day") or not m.expr
                or dimensions_of(m.expr) or not fact.end or not fine(fact.table, m.expr, fact.date, fact.end)):
            continue
        spans = (fact.name, m.expr, m.on == "each_day")
        if spans not in seen_spans:
            seen_spans[spans] = number(overlaps_sql(fact, qualify(m.expr, fact.table), rel(fact.table), by_day=m.on == "each_day"))
        if seen_spans[spans] == 0 and number(f"SELECT count(*) FROM {rel(fact.table)} AS {fact.table}"):
            notes.append(f"measure {m.name}: no value of {m.expr} has two rows of {fact.name} in force at once{' on a day' if m.on == 'each_day' else ''} "
                         f"in the data: use count: same number, faster (agg: count, read: {m.on}; a hint, nothing is changed)")
    # 6. rows of a fact that a dimension of a state per a value finds no row in force for (an order in a currency without a rate)
    for x in model.dimensions.values():
        for name, users in _state_readers(model, x).items():
            g, f = model.facts[name], model.facts[str(x.state)]
            per = model.dimensions[str(x.per)].table
            tables = {g.table, f.table, *(h.to for h in (*(model.route(g, per) or ()), *(model.route(f, per) or ())))}
            if tables <= readable and not any(t in tables for t, _ in missing):
                notes += _not_in_force(model, x, g, users, rows, rel, finish)
    return Report(tuple(problems), tuple(notes))


def _state_readers(model: Model, x: Dimension) -> dict[str, list[str]]:
    """For a dimension of a state looked up per a value (`per`: the rate of a currency): the facts whose base measures
    read it in their value or condition, and those measures."""
    out: dict[str, list[str]] = {}
    if not x.state or not x.per or x.held:      # a count has 0 where none is in force
        return out
    for m in model.measures.values():
        if m.base and x.name in (*dimensions_of(m.expr), *dimensions_of(m.where)):
            out.setdefault(str(m.fact), []).append(m.name)
    return out


def _not_in_force(model: Model, x: Dimension, g: Fact, readers: list[str], rows: Callable[[str], list[Any]], rel: Callable[[str], str],
                  finish: Callable[[str], str]) -> list[str]:
    """The note on the rows of g whose value of the dimension's `per` has no row of its state in force at their time, with
    how many per value (the most first, ten at most): a value read through it is empty there, as meant, yet a value with
    no row at all (a currency without rates) is worth knowing."""
    f, per = model.facts[str(x.state)], model.dimensions[str(x.per)]
    t = g.table
    joins = "".join(f" LEFT JOIN {rel(h.to)} AS {h.to} ON {h.to}.{h.key} = {h.frm}.{h.column}" for h in model.route(g, per.table) or ())
    held = _in_force_rows(model, f, per, rel)
    zone, clock = _between_instants(model, f), g.moment(t)
    if zone is not None:            # told apart by instants, as a dimension of a state is (SEMANTICS section 15)
        clock = g.utc(t, g.clock) or utc_time(clock, f"'{zone}'")
    sql = (f"SELECT a.v, count(*) AS n FROM (SELECT ({per.sql}) AS v, {clock} AS c FROM {rel(t)} AS {t}{joins}) AS a "
           f"LEFT JOIN ({held}) AS s ON s.k = a.v AND s.f <= a.c AND (s.t IS NULL OR s.t > a.c) "
           f"WHERE a.v IS NOT NULL AND a.c IS NOT NULL AND s.f IS NULL GROUP BY a.v ORDER BY n DESC, a.v")
    found = [(str(v), int(n)) for v, n in rows(finish(sql))]
    if not found:
        return []
    total = sum(n for _, n in found)
    each = ", ".join(f"{v} {n:,}" for v, n in found[:10]) + (f" and {len(found) - 10} more" if len(found) > 10 else "")
    return [(f"dimension {x.name}: {total:,} {'row' if total == 1 else 'rows'} of {g.name} have no row of {f.name} in force for their {per.name} "
             f"at their time ({each}); {', '.join(readers)} {'has' if len(readers) == 1 else 'have'} no value there")]


def _between_instants(model: Model, f: Fact) -> str | None:
    """The zone of the clocks of a fact of intervals whose rows start or end at an instant, None where the clocks alone say which row is in force."""
    return model.timezone if model.timezone not in (None, UTC) and (f.utc(f.table, f.date) is not None or f.end_instant is not None) else None


def _in_force_rows(model: Model, f: Fact, per: Dimension, rel: Callable[[str], str]) -> str:
    """SQL (k, f, t): the rows of a fact of intervals with their value of `per`, the moment they start holding and the moment
    they stop (empty: open), as a dimension of a state reads them: until `to`, the end of its `last_day`, the next row of
    the `until_next` key, not after the end of the day of its `latest_end`."""
    t, src, zone = f.table, rel(f.table), _between_instants(model, f)

    def at(wall: str, instant: str | None = None) -> str:
        return wall if zone is None else instant or utc_time(wall, f"'{zone}'")
    if f.until == "until_next":
        src = f"(SELECT __y.*, lead({at(f.start('__y'), f.utc('__y', f.date))}) OVER (PARTITION BY __y.{f.end} ORDER BY {', '.join(duckdb_text(o) for o in order_t(f, '__y'))}) AS __next FROM {src} AS __y)"
        end: str | None = f"{t}.__next"
    elif f.until and f.end:
        raw = qualify(f.end, t)
        opened = f"{raw} IS NULL" + (f" OR CAST({raw} AS DATE) = DATE '{f.open.isoformat()}'" if f.open else "")
        end = f"CASE WHEN {opened} THEN NULL ELSE {at(f'CAST(CAST({raw} AS DATE) + INTERVAL 1 DAY AS DATE)') if f.until == 'last_day' else at(raw, f.ended(t))} END"
    else:
        end = None
    if f.latest_end:
        cap = at(f"CAST(CAST({qualify(f.latest_end, t)} AS DATE) + INTERVAL 1 DAY AS DATE)")
        end = cap if end is None else f"CASE WHEN {end} IS NULL THEN {cap} WHEN {cap} IS NULL OR {end} < {cap} THEN {end} ELSE {cap} END"
    joins = "".join(f" LEFT JOIN {rel(h.to)} AS {h.to} ON {h.to}.{h.key} = {h.frm}.{h.column}" for h in model.route(f, per.table) or ())
    return f"SELECT ({per.sql}) AS k, {at(f.start(t), f.utc(t, f.date))} AS f, {end or 'NULL'} AS t FROM {src} AS {t}{joins}"


def rollup_notes(model: Model, compile: Callable[[Body], Compiled]) -> list[str]:
    """Which rollups the model's saved requests and controls (its typical requests) read, and why the others that hold
    their measures are not read: not built, built for an earlier day than a request reads, or not fitting (a dimension
    it lacks, a grain too coarse). Where the model is tuned, not in the answers: a rollup that is not read changes no
    number (Looker's comments in its SQL tab). `compile` compiles a request with the rollups the database has; a saved
    feature request is given as its feature table (features_saved.py), each of its dates reading the rollups up to it."""
    requests: list[tuple[str, Body]] = [*((_saved(model, s), saved_body(model, s)) for s in model.saved.values()),
                                        *((f"control {c.name}", c.request) for c in model.controls.values())]
    if not model.rollups or not requests:
        return []
    notes: list[str] = []
    read: set[str] = set()
    for what, request in requests:
        each: dict[tuple[str, str], list[RollupUse]] = {}       # (measure, rows) -> the rollups that hold it
        for u in compile(request).rollups:                      # they compile: a model is loaded only so
            each.setdefault((u.measure, u.rows), []).append(u)
        for (measure, rows), uses in each.items():
            hit = list(dict.fromkeys(u.rollup for u in uses if u.verdict == "read"))   # a feature table: each date may read its own
            read.update(hit)
            others = ", ".join(f"{u.rollup}{' on some dates' if u.rollup in hit else ''} ({u.why})" for u in uses if u.verdict != "read")
            notes.append(f"{what}: {measure}{f' ({rows})' if rows else ''} is read from {' and '.join(hit) if hit else 'the rows'}"
                         + (f"; not from {others}" if others else ""))
    notes += [f"rollup {name}: read by none of the saved requests and controls" for name in model.rollups if name not in read]
    return notes


def _saved(model: Model, s: Saved) -> str:
    """How a rollup note names a saved request: a feature table with the number of its dates."""
    dates = saved_dates(model, s)
    return f"saved {s.name}" + (f" (a feature table of {len(dates)} dates)" if dates is not None else "")


def _consequence(target: str, ent: Entity | None) -> str:
    if ent and target == ent.table:
        if ent.anchor is None:
            return f"they form the empty group of the dimensions on {target}"
        return "they belong to no cohort and are left out of life windows and cohort breakdowns"
    return f"they form the empty group of dimensions on {target}"
