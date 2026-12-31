"""A model of this library as an Ossie document (Apache Ossie, the Open Semantic Interchange, 0.3.0.dev0).

What the core of the format says, it says: every table is a dataset (a role is a dataset over the same source), its key
the primary key; the columns keys, joins, dates and measures read are fields, and so is every dimension of a table
(its description, its synonyms in `ai_context`); joins are relationships (a bridge one-to-many); a plain base
measure is a metric of its fact's dataset (`SUM(amount) FILTER (WHERE ...)`), a derived measure over plain measures a
metric of the model (`AGG(orders.revenue) / NULLIF(AGG(customers.new_customers), 0)`, a guard as CASE WHEN).

What it cannot say (the entity and its life windows, cohorts, trims and caps, modifiers, funnels, facts of intervals and
their states, nested measures, dimensions from measures, calendars, controls, saved requests, rollups) is kept whole in
the document's `nonportable_extensions` under the vendor MARATUS, never presented as a metric another tool
would compute differently; `notes` lists each such entry and why (docs/design/osi.md).
"""
from __future__ import annotations

import copy
import datetime as dt
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from sqlglot import exp

from ..formula import REF, FormulaError, columns_in, dimensions_of, parse_formula, placeholders
from ..model import Measure, Model, load
from ..model import build as build_model
from ..model.joined import JOINED
from ..model.private import named_private
from ..model.refs import quantile_of
from ..model.sources import source_of
from .sql import DUCKDB, duck, ossie, parse, portable

VERSION = "0.3.0.dev0"
VENDOR = "MARATUS"       # the vendor_name of this library's extensions (extensions/vendors.md: free-form, upper case)
FORMAT = 1                          # the version of what the extensions hold
CAVEAT = "Caveat: "                 # how a caveat begins among the instructions of `ai_context`: read back as one, which another tool's instructions are not
OWN = ("measures", "dimensions")    # the sections whose portable entries the core holds; the rest is kept whole
OSSIE_AGG = {"sum": "SUM", "count": "COUNT", "count_distinct": "COUNT", "min": "MIN", "max": "MAX", "avg": "AVG", "median": "MEDIAN", "stddev": "STDDEV"}
SECTIONS = {         # what the format has no form for, section by section of a model
    "entity": "whose lives are counted (cohorts, life windows, steps of life, anchors, axes)",
    "entities": "the other entities a request may pick",
    "facts": "dates of rows, entities and intervals of facts (the datasets and relationships hold their tables and joins)",
    "calendar": "the calendar (first day of the week, fiscal and retail periods)",
    "modifiers": "modifiers (filters, trims, caps a request adds to a measure)",
    "funnels": "funnels (steps in order within a time)",
    "controls": "controls (requests checked against SQL written by hand)",
    "saved": "saved requests",
    "rollups": "rollups",
    "samples": "stored samples of the entities",
    "parameters": "parameters (values a request chooses)",
    "min_group": "the merging of small groups",
    "units": "the decimal places of the measures in a unit",
    "watermark": "the last day of each fact's data",
    "as_of_lag": "the day a request is answered as of",
}
FIELD_KEYS = ("name", "expression", "datatype", "dimension", "description", "ai_context", "nonportable_extensions")
DUCK_AGG = {**{k: v.lower() for k, v in OSSIE_AGG.items()}, "stddev": "stddev_samp"}
OWN_CLOCK = "reads a column of time on a clock of its own (`zone` of its table), a column this library makes"


@dataclass(frozen=True, slots=True)
class Exported:
    """An Ossie document of a model, and what only its extension holds (an entry, and why)."""
    document: dict[str, Any]
    notes: tuple[str, ...]

    def yaml(self) -> str:
        return yaml.safe_dump(self.document, sort_keys=False, allow_unicode=True, width=160)

    def json(self) -> str:
        return json.dumps(self.document, ensure_ascii=False, indent=2)


def to_osi(source: str | Path | dict[str, Any]) -> Exported:
    """The model (a YAML file, or a mapping as YAML would hold it) as an Ossie document."""
    from ..extend import resolve
    if isinstance(source, dict):
        model, (raw, _, _) = build_model(copy.deepcopy(source)), resolve(copy.deepcopy(source))
    else:
        text = Path(source).read_text(encoding="utf-8")
        model, (raw, _, _) = load(source), resolve(yaml.safe_load(text), Path(source), text)
    return _Writer(raw, model).run()


def jsonable(value: Any) -> Any:
    """A value of a model as JSON holds it: dates as ISO text, tuples as lists (the format's `data` is JSON)."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    return value


def extension(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"vendor_name": VENDOR, "data": jsonable(data)}]


def expression(tree: exp.Expr) -> dict[str, Any]:
    """An expression object: OSSIE_SQL_2026 when the tree is portable, else DuckDB's SQL only."""
    if portable(tree):
        return {"sql": ossie(tree)}
    return {"nonportable_dialects": [{"dialect": DUCKDB, "expression": duck(tree)}]}


def described(out: dict[str, Any], entry: dict[str, Any], questions: bool = False) -> dict[str, Any]:
    """The entry's description, its synonyms (and questions, as examples) as context for an assistant."""
    if entry.get("description"):
        out["description"] = str(entry["description"])
    ctx: dict[str, Any] = {k: [str(x) for x in entry[w]] for k, w in (("synonyms", "synonyms"), ("examples", "questions")) if entry.get(w) and (questions or w == "synonyms")}
    if entry.get("caveat"):       # for a reader of the core without this library's extension, which holds it as written
        ctx["instructions"] = CAVEAT + str(entry["caveat"])
    if ctx:
        out["ai_context"] = ctx
    return out


class _Dataset:
    """The fields and metrics of one dataset (a table of the model), their names one namespace."""

    def __init__(self, name: str, source: str, own: Mapping[str, str] = MappingProxyType({})):
        self.name, self.source, self.own = name, source, own          # own: the columns the model gives the table's rows, their SQL
        self.fields: dict[str, dict[str, Any]] = {}
        self.plain: dict[str, str] = {}          # a column -> the field that is it, unchanged
        self.metrics: list[dict[str, Any]] = []
        self.taken: set[str] = set()             # names of metrics, reserved before the fields
        self.date: str | None = None             # the field that dates the rows: the first of the time fields
        self.days: list[str] = []                # the dimensions whose values are dates
        self.caveats: list[str] = []             # of the facts on the table

    def add_field(self, name: str, tree: exp.Expr, ext: dict[str, Any], entry: dict[str, Any] | None = None) -> None:
        """A field; a dimension of the model marked `dimension` (as Snowflake marks its dimensions), a column not."""
        field = described({"name": name, "expression": expression(tree)}, entry or {})
        if entry is not None:
            field["dimension"] = {"is_time": False}
            if entry.get("type") == "date":
                field["datatype"] = "Date"
                self.days.append(name)
        field["nonportable_extensions"] = extension(ext)
        self.fields[name] = field
        if isinstance(tree, exp.Column) and not tree.table:
            self.plain.setdefault(tree.name, name)

    def column(self, col: str, time: bool = False) -> str:
        """The field that is this column, added when there is none (a key, a join, a date, what a measure reads)."""
        if col not in self.plain:
            name = col
            while name in self.fields or name in self.taken:
                name += "_column"
            self.add_field(name, parse(self.own[col], DUCKDB) if col in self.own else exp.column(col), {"column": True})
            self.plain[col] = name
        name = self.plain[col]
        if time:
            self.fields[name]["dimension"] = {"is_time": True}
            self.date = self.date or name
        return name

    def document(self, key: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "source": self.source}
        if key is not None:
            out["primary_key"] = [self.column(key)]
        described(out, {"caveat": " ".join(self.caveats)})
        if self.date is not None or not self.metrics:        # else the first of them would date the rows of a fact without a date column
            for name in self.days:
                self.fields[name]["dimension"] = {"is_time": True}
        ranked = sorted(self.fields.values(), key=lambda f: (f["name"] != (out.get("primary_key") or [None])[0], f["name"] != self.date, "dimension" not in f))
        out["fields"] = [{k: f[k] for k in FIELD_KEYS if k in f} for f in ranked]
        if self.metrics:
            out["metrics"] = self.metrics
        return out


class _Writer:
    def __init__(self, raw: dict[str, Any], model: Model):
        self.raw, self.m = raw, model
        self.measures: dict[str, Any] = dict(raw.get("measures") or {})
        self.dimensions: dict[str, Any] = dict(raw.get("dimensions") or {})
        self.names = frozenset(model.measures)
        self.notes: list[str] = []
        self.kept_measures: dict[str, Any] = {}
        self.kept_dimensions: dict[str, Any] = {}
        self.sets = {t: _Dataset(t, source_of(model, t), dict(model.columns_of(t))) for t in model.tables if t not in model.hierarchies and model.grouped(t) is None and model.inputs(t) is None}
        self.base: dict[str, str] = {}           # a portable base measure -> its dataset
        self.trees: dict[str, exp.Expr | None] = {}
        self.facts = [f for f in model.facts.values() if f.of is None and model.grouped(f.table) is None and model.inputs(f.table) is None]     # not a fact read by another date (orders__refunded)

    def run(self) -> Exported:
        for name in self.measures:
            if (why := self._not_base(name)) is None:
                self.base[name] = self.m.facts[str(self.m.measures[name].fact)].table
                self.sets[self.base[name]].taken.add(name)
            elif why:
                self._keep("measure", name, why)
        for name, entry in self.dimensions.items():
            self._dimension(name, entry if isinstance(entry, dict) else {})
        for name in self.base:
            self._base_metric(name)
        self._facts()
        relationships = self._relationships()
        metrics = [m for name in self.measures if name not in self.base and (m := self._derived_metric(name)) is not None]
        doc: dict[str, Any] = {"version": VERSION, "name": self.m.name}
        doc["datasets"] = [s.document(self.m.tables[t] if t not in self.m.bridges else None) for t, s in self.sets.items()]
        if relationships:
            doc["relationships"] = relationships
        if metrics:
            doc["metrics"] = metrics
        kept = {k: v for k, v in self.raw.items() if k not in OWN}
        kept |= {k: v for k, v in (("measures", self.kept_measures), ("dimensions", self.kept_dimensions)) if v}
        self.notes += [f"table {t}: a hierarchy has no form in the format; kept in the extension {VENDOR}" for t in self.m.hierarchies]
        self.notes += [f"table {t}: made of the groups of a fact's rows, which has no form in the format; kept in the extension {VENDOR}" for t in self.m.groups]
        self.notes += [f"table {t}: a union of tables, which has no form in the format; kept in the extension {VENDOR}" for t in self.m.unions]
        self.notes += [f"table {t}: given by SQL of the model, which a document read untrusted never brings in; kept in the extension {VENDOR}" for t in self.m.queries]
        self.notes += [f"table {t}: private: {c}: the format hides no column, so another tool that reads this document shows it; kept in the extension {VENDOR}" for t, c in named_private(self.m)]
        self.notes += [f"{k}: {SECTIONS[k]}; kept in the extension {VENDOR}" for k in kept if k in SECTIONS]
        doc["nonportable_extensions"] = extension({"format": FORMAT, "model": kept})
        return Exported(doc, tuple(self.notes))

    def _keep(self, kind: str, name: str, why: str) -> None:
        (self.kept_measures if kind == "measure" else self.kept_dimensions)[name] = (self.measures if kind == "measure" else self.dimensions)[name]
        self.notes.append(f"{kind} {name}: {why}; kept in the extension {VENDOR}")

    # measures

    def _not_base(self, name: str) -> str | None:
        """Why a measure is no portable base measure: '' for a derived one (decided later), None for a portable one."""
        x = self.m.measures[name]
        if x.nested:
            return "a nested measure (an aggregate over values per entity, dimension or period) has no form in the format"
        if not x.base:
            return ""
        fact = self.m.facts[str(x.fact)]
        if self.m.grouped(fact.table) is not None:
            return f"a measure of {fact.name}, whose table is made of the groups of another fact's rows"
        if self.m.united(fact.table) is not None:
            return f"a measure of {fact.name}, whose table is a union of tables"
        if self.m.queried(fact.table) is not None:
            return f"a measure of {fact.name}, whose table is given by SQL of the model"
        if fact.interval:
            return f"a measure of {fact.name}, a fact of intervals: a state read on days, which a plain aggregate of its rows is not"
        if x.date is not None:
            return f"follows {fact.of}'s other date {x.date}; a dataset has no date of its own per metric"
        if x.via:
            return f"reads {', '.join(f'{t} by the join of {r}' for t, r in x.via)} (`via`); a metric of the format chooses no relationship"
        if fact.versions is not None:
            return f"{fact.name} holds several versions of a record (`versions`), and a plain aggregate of its rows would add them up"
        if fact.stored_totals or fact.needs_one:
            return f"{fact.name} holds rows of several kinds (`{'stored_totals' if fact.stored_totals else 'needs_one'}`), and a plain aggregate of its rows would add them up"
        texts = [t for t in (x.expr, x.where) if t]
        if any(placeholders(t) for t in texts):
            read = [d for t in texts for d in dimensions_of(t)] or ["as_of"]
            return f"reads {{{read[0]}}}, a value through a dimension or the request's day"
        own = set(fact.row_values)
        if own and any(c in own for t in texts for c in columns_in(t)):
            return f"reads a value of the rows around the row ({', '.join(sorted(own))})"
        if any(c in {s.name for _, s in self.m.sessions_in(fact.table)} for t in texts for c in columns_in(t)):
            return "reads the session of a row, a column this library makes"
        if any(c in self._clocks(fact.table) for t in texts for c in columns_in(t)):
            return OWN_CLOCK
        if x.guard:
            return "a guard over other measures on a base measure; give the guard to a derived measure over it"
        return None

    def _clocks(self, table: str) -> set[str]:
        """The columns this library makes of the table's columns on clocks of their own."""
        own = self.m.zones_in(table)
        return {n for z in own for n in (z.zone_name, z.utc_name, *([z.local_name] if z.held == "instant" else []))}

    def _base_metric(self, name: str) -> None:
        x: Measure = self.m.measures[name]
        ds = self.sets[self.base[name]]
        arg = None if x.expr is None else self._on_fields(ds, x.expr)
        where = None if x.where is None else self._on_fields(ds, x.where)
        written = self._aggregate(str(x.agg), arg, where)
        entry = self.measures[name]
        metric = described({"name": name, "expression": written}, entry, questions=True)
        metric["nonportable_extensions"] = extension({"entry": entry, "sql": written.get("sql")})
        ds.metrics.append(metric)

    def _on_fields(self, ds: _Dataset, text: str) -> exp.Expr:
        """A DuckDB expression over a table's columns with each column read as its field."""
        def put(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Column) and not node.table:
                return exp.column(ds.column(node.name))
            return node
        return parse(text, DUCKDB).transform(put)

    @staticmethod
    def _aggregate(agg: str, arg: exp.Expr | None, where: exp.Expr | None) -> dict[str, Any]:
        q = quantile_of(agg)
        trees = [t for t in (arg, where) if t is not None]
        if all(portable(t) for t in trees):
            a = "*" if arg is None else ossie(arg)
            call = (f"PERCENTILE_CONT({q!r}) WITHIN GROUP (ORDER BY {a})" if q is not None
                    else f"COUNT(DISTINCT {a})" if agg == "count_distinct" else f"{OSSIE_AGG[agg]}({a})")
            return {"sql": call + ("" if where is None else f" FILTER (WHERE {ossie(where)})")}
        a = "*" if arg is None else duck(arg)
        call = (f"quantile_cont({a}, {q!r})" if q is not None else f"count(DISTINCT {a})" if agg == "count_distinct" else f"{DUCK_AGG[agg]}({a})")
        return {"nonportable_dialects": [{"dialect": DUCKDB, "expression": call + ("" if where is None else f" FILTER (WHERE {duck(where)})")}]}

    def _derived_metric(self, name: str) -> dict[str, Any] | None:
        if name in self.kept_measures:
            return None
        tree = self._derived(name, ())
        if tree is None:
            if name not in self.kept_measures:
                self._keep("measure", name, "reads a measure with modifiers, a funnel's step or a measure kept in the extension")
            return None
        entry = self.measures[name]
        metric = described({"name": name, "expression": expression(tree)}, entry, questions=True)
        metric["nonportable_extensions"] = extension({"entry": entry, "sql": metric["expression"].get("sql")})
        return metric

    def _derived(self, name: str, seen: tuple[str, ...]) -> exp.Expr | None:
        """A derived measure's formula over AGG(dataset.metric), the derived measures it reads written out, its guard as
        CASE WHEN; None when it reads anything but plain measures of the core."""
        if name in self.trees:
            return self.trees[name]
        x = self.m.measures[name]
        if name in seen or x.base or x.nested or x.funnel is not None or name in self.kept_measures:
            return None
        try:
            tree = self._formula(str(x.expr), (*seen, name))
            guard = None if x.guard is None else self._formula(x.guard, (*seen, name))
        except FormulaError:
            tree = guard = None
        if tree is not None and x.guard is not None:
            tree = None if guard is None else exp.Case(ifs=[exp.If(this=guard, true=tree)])
        self.trees[name] = tree
        return tree

    def _formula(self, text: str, seen: tuple[str, ...]) -> exp.Expr | None:
        f = parse_formula(text, self.names)
        if f.columns or f.keys or any(r.mods for r in f.refs):
            return None
        parts: list[exp.Expr] = []
        for ref in f.refs:
            if ref.name in self.base:
                parts.append(exp.Agg(this=exp.column(ref.name, table=self.base[ref.name])))
            elif (sub := self._derived(ref.name, seen)) is not None:
                parts.append(sub)
            else:
                return None
        def put(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Column) and not node.table and node.name.startswith(REF):
                part = parts[int(node.name[len(REF):])].copy()
                return part if isinstance(part, (exp.Agg, exp.Paren)) else exp.Paren(this=part)
            return node
        return f.tree.copy().transform(put)

    # dimensions, facts, joins

    def _dimension(self, name: str, entry: dict[str, Any]) -> None:
        kind = next((k for k in ("measure", "fact", "facts") if k in entry), None)
        if kind is not None:
            why = {"measure": "a dimension from a measure (a measure counted per entity or per value)",
                   "fact": "a dimension of a state (the value of an interval in force at a row's time)",
                   "facts": "a dimension of facts (a value each fact gives its rows), not a field of one dataset"}[kind]
            self._keep("dimension", name, why)
            return
        dim = self.m.dimensions[name]
        if dim.over:
            self._keep("dimension", name, "a dimension over dimensions (an expression of other dimensions' values), not a field of one dataset")
            return
        if dim.of_facts:        # written with `table`, and reading what a fact's rows have of the rows around them (model/neighbours.py)
            self._keep("dimension", name, f"reads a value of the rows around a row of {dim.of_facts[0][0]}, a column this library makes")
            return
        if dim.bins:
            self._keep("dimension", name, "a column in bins (its values are the bins' lower edges, not the column's)")
            return
        if dim.table in self.m.hierarchies:
            self._keep("dimension", name, f"read through the hierarchy {dim.table} (every node above a row's node)")
            return
        if self.m.grouped(dim.table) is not None:
            self._keep("dimension", name, f"read on {dim.table}, a table made of the groups of a fact's rows")
            return
        if self.m.united(dim.table) is not None:
            self._keep("dimension", name, f"read on {dim.table}, a union of tables")
            return
        if self.m.queried(dim.table) is not None:
            self._keep("dimension", name, f"read on {dim.table}, a table given by SQL of the model")
            return
        if any(c in {s.name for _, s in self.m.sessions_in(dim.table)} for c in columns_in(dim.expr)):
            self._keep("dimension", name, "reads the session of a row, a column this library makes")
            return
        if any(c in self._clocks(dim.table) for c in columns_in(dim.expr)):
            self._keep("dimension", name, OWN_CLOCK)
            return
        self.sets[dim.table].add_field(name, parse(dim.expr, DUCKDB), {"entry": entry, "sql": expression(parse(dim.expr, DUCKDB)).get("sql")}, entry)

    def _facts(self) -> None:
        """The columns of the facts' dates, entities and joins as fields (the dates as time fields, each fact's own
        date first: a reader without this library's extension dates a dataset's metrics by its first time field)."""
        for f in self.facts:
            if f.caveat and f.caveat not in self.sets[f.table].caveats:
                self.sets[f.table].caveats.append(f.caveat)
            if not f.interval and f.date and _plain(f.date):      # a fact without a date has none to show; SQL is in the extension, no field
                self.sets[f.table].column(f.date, time=True)
        for f in self.facts:
            ds = self.sets[f.table]
            others = [] if f.date and not f.interval and not _plain(f.date) else [c for _, c in f.dates]      # beside a date by SQL another date would be the first, and date the rows
            for col in (*others, f.time, *([f.date, f.end if f.until != 'until_next' else None] if f.interval else [])):
                if col and _plain(col):
                    ds.column(col, time=True)

    def _relationships(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()

        def join(frm: str, to: str, col: str) -> None:
            if (frm, to, col) in seen or not _plain(col) or not self.sets.keys() >= {frm, to}:
                return
            seen.add((frm, to, col))
            key = self.m.tables[to]
            if key is None:
                return
            rel: dict[str, Any] = {"name": f"{frm}_to_{to}", "from": frm, "to": to,
                                   "from_columns": [self.sets[frm].column(col)], "to_columns": [self.sets[to].column(key)]}
            while any(r["name"] == rel["name"] for r in out):
                rel["name"] += "_2"
            if to in self.m.bridges:
                rel["cardinality"] = "OneToMany"
            out.append(rel)

        for t, joins in self.m.joins.items():
            for to, col in joins.items():
                join(t, to, col)
        entity = self.m.entity
        for f in self.facts:
            for to, col in f.joins.items():
                join(f.table, to, col)
            if entity is not None and f.entity and f.table != entity.table:
                join(f.table, entity.table, f.entity)
        return out


def _plain(text: str) -> bool:
    try:
        return isinstance(parse(text, DUCKDB), exp.Column) and not text.startswith(JOINED)        # a value through a join: in the extension
    except ValueError:
        return False
