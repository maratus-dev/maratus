"""A draft of the business rules from a query history (docs/design/drafts.md): the measures, conditions, dimensions and
joins a log of past SQL queries repeats, written as a model with each query as its control, the definitions two
analysts disagree on side by side with the difference between them, every entry with the queries it came from and how
sure the reading is. A draft for a person to accept, never a model taken silently.

    from maratus.drafts import draft
    d = draft("queries.jsonl", "shop.duckdb")
    print(d.report())          # markdown
    open("model.yaml", "w").write(d.yaml())
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..model import Model
from ..quack import opened
from ..reconcile import Reconciliation
from .exprs import Unread
from .history import read_history
from .log import Entry, LogError, read_log
from .mine import Definition, Plan, Source, mine
from .missed import easily_missed
from .model import Dropped, loaded, model_of
from .parse import Query, read_query
from .readings import Reading, readings
from .tables import Tables
from .write import Disagreement, Said, model_yaml, queries, report

__all__ = ["Draft", "LogError", "draft", "read_history"]


@dataclass(frozen=True, slots=True)
class Draft:
    """The draft: the model's mapping (only what loads), the built Model, what each entry came from and how sure it is,
    the controls run on the data, the disagreements with their differences, and what was not read or left out."""
    title: str
    model: dict[str, Any]
    built: Model | None
    plan: Plan
    said: dict[tuple[str, str], Said]
    reconciliation: Reconciliation | None
    disagreements: tuple[Disagreement, ...]
    skipped: tuple[tuple[int, str], ...]
    dropped: tuple[Dropped, ...]
    entries: int
    readings: tuple[Reading, ...] = ()     # other readings of the queries, with their numbers: never verified
    missed: tuple[tuple[str, tuple[int, ...]], ...] = ()       # what queries do that is easily missed, and which

    def yaml(self) -> str:
        """The model file: the draft's entries, a comment with the sources and certainty above each."""
        return model_yaml(self.model, self.said)

    def report(self) -> str:
        """The report in markdown: the disagreements with their differences, every entry with its sources and certainty, the
        controls run, what was not read or left out and why."""
        read = self._read()
        counts = {"entries": self.entries, "read": read, "unread": len(self.plan.unread), "skipped": self.entries - read - len(self.plan.unread)}
        return report(self.title, self.plan, self.model, self.said, self.disagreements, str(self.reconciliation) if self.reconciliation is not None else "",
                      counts, self.skipped, [(d.section, d.name, d.error) for d in self.dropped], self.readings, self.missed)

    @property
    def ok(self) -> bool:
        """Every control the draft holds gives the queries' own numbers."""
        return self.reconciliation is None or bool(self.reconciliation.ok)

    def _defs(self) -> list[Definition]:
        return [d for versions in self.plan.defs.values() for d in versions]

    def _read(self) -> int:
        return len({q.entry.n for d in self._defs() for q in d.queries})


def draft(log: str | Path | Iterable[Mapping[str, Any] | str], con: Any, dialect: str = "duckdb") -> Draft:
    """The draft of a query log (a file: .jsonl, .json, .csv or .sql; or the entries already read) over the tables of a
    DuckDB connection or file the queries read. `dialect`: the SQL of the log, as sqlglot names it."""
    if isinstance(con, (str, Path)):
        con = opened(con)
    entries, skipped = read_log(log)
    db = Tables(con)
    qs, unread = _read(entries, db, dialect)
    missed = _missed(entries, db, dialect)
    plan = mine(qs, db, dialect)
    plan.unread[:0] = unread
    raw, built, dropped = loaded(model_of(plan))
    reconciliation: Reconciliation | None = None
    disagreements: tuple[Disagreement, ...] = ()
    other: tuple[Reading, ...] = ()
    if built is not None:
        from .. import Engine
        engine = Engine(built, con=con, check_keys=False)      # controls and rows: no note read, no profile
        reconciliation = engine.reconcile() if built.controls else None
        disagreements = tuple(_disagreements(engine, plan, raw))
        other = tuple(readings(raw, built, con, db))
    said = _said(plan, reconciliation)
    title = Path(log).name if isinstance(log, (str, Path)) else "a query log"
    gone = [(s.n, s.reason) for s in skipped] + [(e.n, why) for e, why in plan.unread]
    return Draft(title, raw, built, plan, said, reconciliation, disagreements, tuple(sorted(gone)), tuple(dropped), len(entries) + len(skipped), other, missed)


def _read(entries: list[Entry], db: Tables, dialect: str) -> tuple[list[Query], list[tuple[Entry, str]]]:
    qs: list[Query] = []
    unread: list[tuple[Entry, str]] = []
    seen: dict[str, int] = {}
    for e in entries:
        same = " ".join(e.text.split()).rstrip(";").strip().lower()
        if same in seen:
            unread.append((e, f"the same statement as query {seen[same]}"))
            continue
        seen[same] = e.n
        try:
            qs.append(read_query(e, db, dialect, extended=True))
        except Unread as why:
            unread.append((e, str(why)))
    return qs, unread


def _missed(entries: list[Entry], db: Tables, dialect: str) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """What the queries of the log do that is easily missed, also those not read, each with the queries it is true of."""
    by_text = {" ".join(e.text.split()): easily_missed(e.text, db, dialect) for e in {" ".join(e.text.split()): e for e in entries}.values()}
    out: dict[str, list[int]] = {}
    for e in entries:
        for said in by_text[" ".join(e.text.split())]:
            out.setdefault(said, []).append(e.n)
    return tuple((said, tuple(ns)) for said, ns in out.items())


def _disagreements(engine: Any, plan: Plan, raw: dict[str, Any]) -> list[Disagreement]:
    from .. import QueryError
    measures = raw.get("measures") or {}
    out: list[Disagreement] = []
    for alias, versions in plan.defs.items():
        kept = [d for d in versions if d.name in measures]
        if len(kept) < 2:
            continue
        rows = tuple((d.name, plan.ref(d), _words(plan, d), Source.of(d.queries)) for d in kept)
        differences: list[tuple[str, str, int]] = []
        first = kept[0]
        for d in kept[1:]:
            grain = _shared_grain(plan, first, d)
            runs: list[tuple[str, dict[str, Any]]] = [(f"From `{first.name}` to `{d.name}`, in all:", {})]
            if grain:
                runs.append((f"By {grain}, the grain the queries of both use:", {"by": [grain]}))
            for head, by in runs:
                try:
                    result = engine.difference({"measures": [plan.ref(first)], **by, "min_group": False}, {"measures": [plan.ref(d)], **by, "min_group": False})
                    differences.append((head, result.text(max_rows=None), len(result.rows)))
                except QueryError as e:
                    differences.append((head, f"refused: {e}", 0))
        out.append(Disagreement(alias, rows, tuple(differences)))
    return out


def _shared_grain(plan: Plan, a: Definition, b: Definition) -> str | None:
    """The calendar grain the queries of both definitions group by, the most used one."""
    def grains(d: Definition) -> Counter[str]:
        out: Counter[str] = Counter()
        for q in d.queries:
            date = plan.facts[q.fact].date
            out.update(k.grain for k in q.keys if k.grain and k.table == q.fact and k.column == date)
        return out
    ga, gb = grains(a), grains(b)
    shared = sorted(set(ga) & set(gb), key=lambda g: (-(ga[g] + gb[g]), g))
    return shared[0] if shared else None


def _words(plan: Plan, d: Definition) -> str:
    text = d.formula
    for i in range(len(d.aggs) - 1, -1, -1):
        text = text.replace(f"__m{i}", d.aggs[i].words())
    rules = sorted(plan.mods[r].cond.sql for r in d.rules)
    return text + (f", only where {' and '.join(rules)}" if rules else "")


def _said(plan: Plan, reconciliation: Reconciliation | None) -> dict[tuple[str, str], Said]:
    """How sure the draft is of each entry, by the rules of docs/design/drafts.md ("Certainty")."""
    out: dict[tuple[str, str], Said] = {}
    results = {o.name: o for o in (reconciliation.outcomes if reconciliation is not None else ())}
    by_measure: dict[str, list[Any]] = {}
    for c in plan.controls:
        if c.name in results:
            for m in c.measures:
                by_measure.setdefault(m, []).append(results[c.name])
    guessed = {f.table for f in plan.facts.values() if f.guessed}
    for alias, versions in plan.defs.items():
        for d in versions:
            s = Source.of(d.queries)
            checks = by_measure.get(d.name, [])
            bad = [o.name for o in checks if not o.ok]
            passed = f"; {len(checks) - len(bad)} of {len(checks)} controls give its queries' numbers" if checks else "; no control"
            why = f"{queries(s)}{passed}"
            if len(versions) > 1:
                out[("measures", d.name)] = Said("low", f"one of {len(versions)} definitions of {alias} (see Disagreements); {why}")
            elif bad or any(a.fact in guessed for a in d.aggs):
                out[("measures", d.name)] = Said("low", why + (f"; differs: {', '.join(bad)}" if bad else "; the date of its fact was guessed"))
            elif len(s.queries) >= 2 and (len(s.authors) >= 2 or (not s.authors and len(s.queries) >= 3)):
                out[("measures", d.name)] = Said("high", why)
            else:
                out[("measures", d.name)] = Said("medium", why)
    users: dict[str, set[str]] = {}
    for versions in plan.defs.values():
        for d in versions:
            for a in d.aggs:
                users.setdefault(plan.bases[a], set()).add(d.name)
    for a, name in plan.bases.items():
        if ("measures", name) not in out:
            out[("measures", name)] = Said("medium", f"{a.words()}: the base of {', '.join(sorted(users.get(name, set()) - {name}))}")
    for name, entry in plan.inner.items():
        out[("measures", name)] = Said("medium", f"{entry['expr']} per group: what {', '.join(n for x, n in plan.bases.items() if x.of and plan.nested[x]['of'] == name)} aggregates")
    for mod in plan.mods.values():
        n, who = len(mod.source.queries), len(mod.source.authors)
        part = f"; part of the definition of {', '.join(mod.rule_of)}" if mod.rule_of else ""
        out[("modifiers", mod.name)] = Said("high" if n >= 2 and who >= 2 else "medium" if n >= 2 else "low", f"in {queries(mod.source)}{part}")
    for dim in plan.dims.values():
        if dim.grouped:
            out[("dimensions", dim.name)] = Said("high" if dim.grouped >= 2 else "medium", f"grouped by in {queries(dim.source)}")
        else:
            out[("dimensions", dim.name)] = Said("medium", f"a column of the conditions of {queries(dim.source)}")
    for f in plan.facts.values():
        out[("facts", f.name)] = Said("low", f"dated by {f.date}, the only date column of {f.table} without empty values: no query cuts or groups by a date of it") if f.guessed else \
            Said("high", f"the rows of {queries(f.source)}, dated by {f.date}, the date they cut or group by")
    joins: dict[str, list[Any]] = {}
    for j in plan.joins:
        joins.setdefault(j.edge.one.table, []).append(j)
    for table, js in joins.items():
        parts = []
        for j in js:
            lost = (f" ({j.orphans:,} row{'s' if j.orphans > 1 else ''} of {j.edge.many.table} without one: an inner join of a query leaves "
                    f"out what reaches them, the model keeps it, in the empty group)") if j.orphans else ""
            parts.append(f"{j.edge.many.sql()} -> {j.edge.one.sql()} in {queries(j.source)}{lost}")
        role = f"{plan.roles[table].table} in another role, joined by {', '.join(plan.roles[table].by)}; " if table in plan.roles else ""
        out[("tables", table)] = Said("medium" if any(j.orphans for j in js) else "high", role + "the key is unique in the data; " + "; ".join(parts))
    if plan.entity:
        out[("entity", "entity")] = Said("medium", plan.entity_why)
    for c in plan.controls:
        o = results.get(c.name)
        why = (f"{queries(Source.of([c.query]))}: " + ("the engine gives the query's numbers" if o.ok else "DIFFERS: " + "; ".join(o.problems[:2]))) if o else "not run"
        why += "".join(f"; {n}" for n in c.notes)
        out[("controls", c.name)] = Said("high" if o is not None and o.ok else "low", why)
    return out
