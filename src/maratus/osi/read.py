"""An Ossie document as a model of this library.

From the core of the format alone: a dataset is a table (its primary key the key; a source other than its name a
role of another dataset, or the model's `source:` key, or — trusted — a name given to the Engine as `tables`), a
relationship a join (one-to-many to a dataset without metrics: a bridge; a self-relationship or a second join to one
dataset a role named after the relationship), a field a dimension, a metric measures (metrics.py), a dataset with
metrics a fact dated by its first time field or undated when it has none (docs/design/undated-facts.md). A document
this library wrote also carries the model's own entries in the extension MARATUS: read trusted they are
taken back as they were; read untrusted every SQL key is checked against the same list and the parts that pass are
kept, the rest left out with a note that names them (untrusted.py).

What cannot be read is listed in `notes`, never dropped in silence: a field or metric written only in another tool's
dialect, an aggregate the model has not, a composite key, a join of several columns, a second join that cannot make
a role.

A document comes from elsewhere, so it is read untrusted unless `trust` says otherwise: every expression of its fields
and metrics, and every SQL key of its extension, must pass `sql.checked` (columns, arithmetic, comparisons, CASE and
a list of known functions; a subquery, a table function or a file function is refused with an error naming the field),
a dataset's source is a table's name, and `extends`, `map` and `except` are not read from the extension. Its YAML may
not expand past MAX_NODES values (an alias bomb), and names and texts reach the written YAML quoted, or escaped in its
comments.
"""
from __future__ import annotations

import copy
import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from sqlglot import exp

from ..formula import is_name
from ..model import ModelError
from ..model import build as build_model
from ..model.refs import FISCAL_GRAINS, GRAINS, PERIOD, RETAIL_GRAINS
from ..model.sources import is_table_name
from .ident import ident, primary_key
from .metrics import Metrics, Refused
from .sql import DUCKDB, OSSIE, ExpressionError, checked, parse
from .structure import Structure
from .untrusted import clean_dimension_entry, clean_measure_entry, clean_model
from .write import CAVEAT, FORMAT, VENDOR, VERSION

ANSI = "ANSI_SQL"
TEMPORAL = ("Date", "Time", "DateTime", "DateTimeTz")
RESERVED = frozenset({*GRAINS, *FISCAL_GRAINS, *RETAIL_GRAINS, PERIOD, "as_of"})
RESERVED_PREFIXES = ("cohort_", "life_", "stage_", "lifecycle_")
MAX_NODES = 1_000_000                    # values of a document, its aliases expanded: far past any real model's
TRUST = "import it with --trust (from_osi(..., trust=True)) only if you would run its SQL yourself"


class OsiError(ValueError):
    """A document that is not an Ossie model, or whose model does not load."""


@dataclass(frozen=True, slots=True)
class Imported:
    """A model read from an Ossie document: the model as YAML holds it (its physical tables are `source:` keys on
    tables and facts), the table overrides a trusted document's sources that are not table names (`Engine(model,
    tables=...)`; empty otherwise), and what was not read."""
    model: dict[str, Any]
    tables: dict[str, str]
    notes: tuple[str, ...]

    def yaml(self) -> str:
        head = ["# Read from an Ossie document by maratus (python -m maratus osi import)."]
        if self.tables:
            head += ["# Table overrides (a trusted document's source that is not a table name): Engine(model, tables={...})",
                     *(f"#   {printable(t)}: {printable(s)}" for t, s in self.tables.items())]
        if self.notes:
            head += ["# Not read, or read differently:", *(f"#   - {printable(n)}" for n in self.notes)]
        return "\n".join(head) + "\n" + yaml.safe_dump(self.model, sort_keys=False, allow_unicode=True, width=160)

    def engine(self, con: Any = None, dialect: Any = None) -> Any:
        from .. import Engine
        return Engine(build_model(copy.deepcopy(self.model)), self.tables, con, dialect)


def from_osi(source: str | Path | dict[str, Any], extension: bool = True, dates: dict[str, str] | None = None, trust: bool = False) -> Imported:
    """The model of an Ossie document (a YAML or JSON file, or the parsed mapping). `extension`: take this library's own
    entries back from its extension when the document has one (false: the core alone). `dates`: dataset -> the column
    that dates its rows, for a dataset with metrics and no time field (or another than its first). `trust`: the
    document's SQL is run as written and its extension is read whole, as a model file's would be; without it every expression is checked (`sql.checked`) and the extension's SQL keys too, keeping the parts that pass and leaving the
    rest out with a note."""
    try:
        doc = source if isinstance(source, dict) else yaml.safe_load(Path(source).read_text(encoding="utf-8"))
        _bounded(doc)
    except RecursionError as e:
        raise OsiError("the document is nested too deep to be a model") from e
    return _Reader(copy.deepcopy(doc), extension, dict(dates or {}), trust).run()


def _bounded(doc: Any) -> None:
    """OsiError when the document holds more than MAX_NODES values with its YAML aliases expanded (a few lines of
    aliases can stand for billions of values); each shared value is counted once per place it stands."""
    sizes: dict[int, int] = {}
    inside: set[int] = set()
    big = OsiError(f"the document holds more than {MAX_NODES:,} values with its YAML aliases expanded: not a model")

    def size(v: Any) -> int:
        if not isinstance(v, (dict, list)):
            return 1
        if id(v) in inside:
            raise OsiError("the document refers to itself (a YAML alias inside its own anchor)")
        if id(v) not in sizes:
            inside.add(id(v))
            n = 1
            for x in v.values() if isinstance(v, dict) else v:
                n += size(x)
                if n > MAX_NODES:
                    raise big
            inside.discard(id(v))
            sizes[id(v)] = n
        return sizes[id(v)]
    size(doc)


def printable(text: str) -> str:
    """A text of the document on one line of a comment: line breaks and other control characters escaped."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(text))


def ours(item: dict[str, Any]) -> dict[str, Any] | None:
    """The data of this library's extension on an object of the document, if it has one, its dates as dates again."""
    for e in item.get("nonportable_extensions") or []:
        if isinstance(e, dict) and e.get("vendor_name") == VENDOR and isinstance(e.get("data"), dict):
            out = dated(e["data"])
            return out if isinstance(out, dict) else None
    return None


DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
MOMENT = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?")


def dated(value: Any) -> Any:
    """The extension's values with the text of a date or a time read as one, as YAML reads them unquoted (the format's
    data is JSON, which has no dates: write.jsonable wrote them as ISO text)."""
    if isinstance(value, dict):
        return {k: dated(v) for k, v in value.items()}
    if isinstance(value, list):
        return [dated(v) for v in value]
    if isinstance(value, str) and DATE.fullmatch(value):
        return dt.date.fromisoformat(value)
    if isinstance(value, str) and MOMENT.fullmatch(value):
        return dt.datetime.fromisoformat(value)
    return value


@dataclass(slots=True)
class _Field:
    name: str
    raw: dict[str, Any]
    tree: exp.Expr | None          # its expression in DuckDB's SQL, over the source's columns
    why: str = ""                  # why there is none
    sql: str | None = None         # the core's expression as written


@dataclass(slots=True)
class _Set:
    name: str                       # as written
    table: str                      # the model's table
    source: str
    raw: dict[str, Any]
    fields: dict[str, _Field] = field(default_factory=dict)    # by lower-case name
    source_is_name: bool = True     # the source is a table's name, not a query of a trusted document

    def plain(self, name: str) -> str | None:
        f = self.fields.get(name.lower())
        return f.tree.name if f is not None and isinstance(f.tree, exp.Column) and not f.tree.table else None


class _Reader:
    def __init__(self, doc: Any, extension: bool, dates: dict[str, str], trust: bool):
        self.doc = self._unwrap(doc)
        self.trust = trust
        self.notes: list[str] = []
        self.told: list[str] = []                # what has instructions for an assistant, for which a model has no key
        data = ours(self.doc) if extension else None
        raw_ext = data.get("model") if data and data.get("format") == FORMAT and isinstance(data.get("model"), dict) else None
        self.ext: dict[str, Any] | None = raw_ext if trust else None
        self.left_out = False
        if raw_ext is not None and not trust:
            self.ext, left = clean_model(raw_ext)
            self.notes += left
            self.left_out = bool(left)
        self.dates = {k.lower(): v for k, v in dates.items()}
        self.sets: dict[str, _Set] = {}
        self.facts: dict[str, dict[str, Any]] = {}       # facts made for datasets (the core alone)
        self.measures: dict[str, dict[str, Any]] = {}
        self.metric_names: dict[tuple[str, str], str] = {}

    def _unwrap(self, doc: Any) -> dict[str, Any]:
        if not isinstance(doc, dict):
            raise OsiError("an Ossie document is a mapping with version, name and datasets")
        if "semantic_model" in doc:                      # before 0.3.0: an array of models
            models = doc["semantic_model"]
            if not isinstance(models, list) or len(models) != 1:
                raise OsiError("the document holds several models (semantic_model, before 0.3.0): write one document per model")
            doc = {**models[0], "version": doc.get("version")}
        if not isinstance(doc.get("datasets"), list) or not doc["datasets"]:
            raise OsiError("an Ossie document needs a non-empty list of datasets")
        out: dict[str, Any] = doc
        return out

    def run(self) -> Imported:
        if self.doc.get("version") != VERSION:
            self.notes.append(f"the document's version is {self.doc.get('version')!r}, read as {VERSION}")
        self._datasets()
        model: dict[str, Any] = {k: copy.deepcopy(v) for k, v in (self.ext or {}).items() if k not in ("measures", "dimensions")}
        model.setdefault("name", str(self.doc.get("name") or "model"))
        names = self._metric_names()
        dimensions = {**copy.deepcopy((self.ext or {}).get("dimensions") or {}), **self._dimensions(names)}
        self.measures = copy.deepcopy((self.ext or {}).get("measures") or {})
        self._metrics()
        self._instructed()
        structure = Structure(self.sets, self.facts, self.doc, self.notes)
        tables = structure.build(model) if self.ext is None else structure.sources(model)
        known = set(model.get("tables") or {}) | {str(v.get("table", k)) for k, v in (model.get("facts") or {}).items() if isinstance(v, dict)}
        for dname, dv in list(dimensions.items()):
            if isinstance(dv, dict) and isinstance(dv.get("table"), str) and dv["table"] not in known:
                del dimensions[dname]
                self.notes.append(f"dimension {dname}: its table {dv['table']} was left out; left out")
        if dimensions:
            model["dimensions"] = dimensions
        if self.measures:
            model["measures"] = self.measures
        _clean_words(model, self.notes)
        _ordered(model)
        if not self.left_out:
            try:
                build_model(copy.deepcopy(model))
            except ModelError as e:
                raise OsiError(f"the model read from the document does not load: {printable(str(e))}" + "".join(f"\n  - {printable(n)}" for n in self.notes)) from e
        else:
            self._build_after_left_out(model)
        return Imported(model, tables, tuple(printable(n) for n in self.notes))

    def _words(self, entry: dict[str, Any], raw: dict[str, Any], what: str, questions: bool = False) -> dict[str, Any]:
        """The description (or display name), and of `ai_context` the synonyms, the caveat (and example questions)."""
        description = raw.get("description") or raw.get("display_name")
        if description:
            entry["description"] = str(description)
        ctx = raw.get("ai_context")
        if isinstance(ctx, dict):
            if ctx.get("synonyms"):
                entry["synonyms"] = [str(x) for x in ctx["synonyms"]]
            if questions and ctx.get("examples"):
                entry["questions"] = [str(x) for x in ctx["examples"]]
        if (caveat := _caveat(raw)) is not None:
            entry["caveat"] = caveat
        elif (text := _instructions(raw)) and text != str(entry.get("caveat", "")).strip():       # equal: a document from before the mark
            self.told.append(what)
        return entry

    def _instructed(self) -> None:
        """A note that names what the document tells an assistant and a model has no key for."""
        told = ["the model"] if _instructions(self.doc) else []
        for s in self.sets.values():
            if _instructions(s.raw) and (_caveat(s.raw) is None or (self.ext is None and s.table not in self.facts)):
                told.append(f"dataset {s.name}")
        told += [f"relationship {r.get('name')}" for r in self.doc.get("relationships") or [] if isinstance(r, dict) and _instructions(r)]
        if told := told + self.told:
            self.notes.append(f"instructions for an assistant (`ai_context`), for which a model has no key: {', '.join(told)}; not read; a warning of the author's "
                              f"goes under `caveat`")

    def _build_after_left_out(self, model: dict[str, Any]) -> None:
        """Check a model some of whose parts were left out: entries that only read a left-out part go too, each with a
        note that names it; anything else that fails is an OsiError as for any document."""
        sections = {"measure": "measures", "dimension": "dimensions", "fact": "facts", "modifier": "modifiers", "funnel": "funnels",
                    "experiment": "experiments", "control": "controls", "saved request": "saved", "saved": "saved", "rollup": "rollups",
                    "table": "tables"}
        for _ in range(500):
            try:
                build_model(copy.deepcopy(model))
                return
            except ModelError as e:
                m = re.match(r"([a-z]+(?: [a-z]+)?) ([^:]+):", str(e))
                kind = m[1] if m else None
                name = m[2].strip() if m else None
                section = sections.get(kind) if kind else None
                if section is None or name is None or not isinstance(model.get(section), dict) or name not in model[section]:
                    raise OsiError(f"the model read from the document does not load: {printable(str(e))}"
                                   + "".join(f"\n  - {printable(n)}" for n in self.notes)) from e
                del model[section][name]
                self.notes.append(f"{kind} {name}: {e}; left out")
        raise OsiError("the model read from the document does not load after 500 entries were left out")

    # datasets and fields

    def _datasets(self) -> None:
        for d in self.doc["datasets"]:
            if not isinstance(d, dict) or not d.get("name") or not d.get("source"):
                raise OsiError(f"a dataset needs a name and a source: {d!r}")
            source_is_name = is_table_name(str(d["source"]))        # [catalog.][schema.]table
            s = _Set(str(d["name"]), ident(d["name"]), str(d["source"]), d, source_is_name=source_is_name)
            if not self.trust and not source_is_name:
                raise OsiError(f"dataset {printable(s.name)}: the source '{printable(s.source)}' is not a table's name ([schema.]table); {TRUST}")
            if s.name.lower() in self.sets:
                raise OsiError(f"two datasets named {printable(s.name)}")
            for f in d.get("fields") or []:
                s.fields[str(f["name"]).lower()] = self._field(s, f)
            self.sets[s.name.lower()] = s

    def _field(self, s: _Set, f: dict[str, Any]) -> _Field:
        e = f.get("expression") or {}
        sql = e.get("sql")
        text, dialect, dialects = written(e)
        if text is None:
            return _Field(str(f["name"]), f, None, f"written only in the dialects {', '.join(dialects) or '(none)'}", sql)
        try:
            tree = parse(text, dialect)
        except ExpressionError as err:
            return _Field(str(f["name"]), f, None, str(err), sql)
        self._check(tree, f"field {s.name}.{f['name']}")
        if any(isinstance(n, exp.Window) for n in tree.walk()):
            return _Field(str(f["name"]), f, None, "a window function in a field (a value over other rows: a request's formula here)", sql)
        if any(isinstance(n, exp.AggFunc) for n in tree.walk()):
            return _Field(str(f["name"]), f, None, "an aggregate in a field (a field is a value of a row)", sql)
        return _Field(str(f["name"]), f, tree, "", sql)

    def _check(self, tree: exp.Expr, where: str) -> None:
        """A document read untrusted: OsiError naming the field or metric whose expression holds what is not allowed."""
        if self.trust:
            return
        try:
            checked(tree)
        except ExpressionError as e:
            raise OsiError(f"{printable(where)}: {printable(str(e))}; {TRUST}") from e

    def _set(self, name: str) -> _Set:
        s = self.sets.get(name.lower())
        if s is None:
            raise Refused(f"unknown dataset {name}")
        return s

    def _field_tree(self, dataset: str, name: str) -> exp.Expr:
        f = self._set(dataset).fields.get(name.lower())
        if f is None:
            raise Refused(f"{dataset} has no field {name}")
        if f.tree is None:
            raise Refused(f"reads the field {dataset}.{f.name}, {f.why}")
        return f.tree

    # names

    def _metric_names(self) -> set[str]:
        """The measure each metric becomes: its own name, the dataset's before it where two datasets (or the model)
        have one by that name."""
        count: dict[str, int] = {}
        metrics = [(s, m) for s in self.sets.values() for m in s.raw.get("metrics") or []] + [(None, m) for m in self.doc.get("metrics") or []]
        for _, m in metrics:
            count[ident(m["name"]).lower()] = count.get(ident(m["name"]).lower(), 0) + 1
        out: set[str] = set(self.ext.get("measures") or {}) if self.ext else set()
        for s, m in metrics:
            name = ident(m["name"])
            if s is not None and count[name.lower()] > 1:
                name = f"{s.table}_{name}"
            if not is_name(name):
                name = f"{name}_measure"
            while name in out:
                name += "_2"
            if name != m["name"]:
                self.notes.append(f"metric {'' if s is None else s.name + '.'}{m['name']} is the measure {name}")
            out.add(name)
            self.metric_names[("" if s is None else s.name.lower(), str(m["name"]).lower())] = name
        return out

    def _dimensions(self, measures: set[str]) -> dict[str, dict[str, Any]]:
        """Every field as a dimension of its dataset's table, but the columns this library wrote for its keys, dates and
        measures, and the fields without `dimension` in a document that marks its dimensions with it, not only its time
        fields (Snowflake's semantic views write their facts so: columns to aggregate, not to group by). A name met in two datasets keeps
        it where the field is the dataset's key, the dataset's before it elsewhere."""
        wanted: list[tuple[_Set, _Field, dict[str, Any] | None]] = []
        columns: list[str] = []
        marked = any(isinstance(f.raw.get("dimension"), dict) and f.raw["dimension"].get("is_time") is not True
                     for s in self.sets.values() for f in s.fields.values())
        for s in self.sets.values():
            for f in s.fields.values():
                mine = ours(f.raw) if self.ext is not None else None
                if mine and mine.get("column"):
                    continue
                if marked and "dimension" not in f.raw and not (mine and mine.get("entry")):
                    columns.append(f"{s.name}.{f.name}")
                    continue
                wanted.append((s, f, mine))
        if columns:
            self.notes.append("fields without `dimension` in a document that marks its dimensions, read as columns for keys, joins and "
                              "metrics, not as dimensions: " + ", ".join(columns))
        count: dict[str, int] = {}
        for _, f, _ in wanted:
            count[ident(f.name).lower()] = count.get(ident(f.name).lower(), 0) + 1
        keys: dict[str, int] = {}
        for s, f, _ in wanted:
            if primary_key(s.raw) == [f.name.lower()]:
                keys[ident(f.name).lower()] = keys.get(ident(f.name).lower(), 0) + 1
        out: dict[str, dict[str, Any]] = {}
        taken = {n.lower() for n in measures} | {n.lower() for n in (self.ext or {}).get("dimensions") or {}}
        renamed = []
        for s, f, mine in wanted:
            name, n = ident(f.name), ident(f.name).lower()
            home = keys.get(n) == 1 and primary_key(s.raw) == [f.name.lower()]      # the one dataset whose key it is
            if mine and isinstance(mine.get("entry"), dict):
                pass                                    # this library's own: its name stays
            elif n in taken or _reserved(name) or (count[n] > 1 and not home):
                name = f"{s.table}_{name}"
            while name.lower() in taken:
                name += "_2"
            if f.tree is None:
                self.notes.append(f"field {s.name}.{f.name}: {f.why}; not read")
                continue
            if name != f.name:
                renamed.append(f"{s.name}.{f.name} -> {name}")
            taken.add(name.lower())
            out[name] = self._dimension(s, f, name, mine)
        if renamed:
            self.notes.append("dimensions renamed (a name met twice, or one the model keeps for its own keys): " + ", ".join(renamed))
        return out

    def _dimension(self, s: _Set, f: _Field, name: str, mine: dict[str, Any] | None) -> dict[str, Any]:
        entry: dict[str, Any] = {}
        if mine and isinstance(mine.get("entry"), dict):
            if mine.get("sql") == f.sql:
                entry = copy.deepcopy(mine["entry"])
                if not self.trust:
                    clean, why = clean_dimension_entry(name, entry)
                    if clean is None:
                        self.notes.append(f"dimension {name}: extension entry: {why}; left out (read from the document's core)")
                        entry = {}
                    else:
                        entry = clean
                if entry:
                    entry = {k: v for k, v in entry.items() if k not in ("description", "synonyms")}
                    return self._words(entry, f.raw, f"field {s.name}.{f.name}")
            else:
                self.notes.append(f"dimension {name}: its expression was changed in the document; read from the document")
        assert f.tree is not None
        entry["table"] = s.table
        if isinstance(f.tree, exp.Column) and not f.tree.table and f.tree.name == name:
            entry.pop("expr", None)
        else:
            entry["expr"] = f.tree.sql(dialect="duckdb")
        if f.raw.get("datatype") == "Date":
            entry["type"] = "date"
        return self._words(entry, f.raw, f"field {s.name}.{f.name}")

    # metrics

    def _metrics(self) -> None:
        reader = Metrics(self._field_tree, lambda d: self._set(d).name, self._fact, self._measure_of, lambda n: n in self.measures)
        for s in self.sets.values():
            for m in s.raw.get("metrics") or []:
                self._metric(reader, m, s)
        for m in self.doc.get("metrics") or []:
            self._metric(reader, m, None)
        self.notes += reader.notes

    def _measure_of(self, dataset: str, metric: str) -> str:
        name = self.metric_names.get((dataset.lower(), metric.lower()))
        if name is None:
            raise Refused(f"{dataset} has no metric {metric}")
        if name not in self.measures:
            raise Refused(f"reads {dataset}.{metric}, which was not read")
        return name

    def _metric(self, reader: Metrics, m: dict[str, Any], s: _Set | None) -> None:
        name = self.metric_names[("" if s is None else s.name.lower(), str(m["name"]).lower())]
        where = f"metric {'' if s is None else s.name + '.'}{m['name']}"
        e = m.get("expression") or {}
        sql = e.get("sql")
        mine = ours(m) if self.ext is not None else None
        if mine and isinstance(mine.get("entry"), dict):
            if mine.get("sql") == sql:
                entry = copy.deepcopy(mine["entry"])
                if not self.trust:
                    clean, why = clean_measure_entry(name, entry)
                    if clean is None:
                        self.notes.append(f"{where}: extension entry: {why}; left out (read from the document's core)")
                        entry = None
                    else:
                        entry = clean
                if entry is not None:
                    entry = {k: v for k, v in entry.items() if k not in ("description", "synonyms", "questions")}
                    self.measures[name] = self._words(entry, m, where, questions=True)
                    return
            else:
                self.notes.append(f"{where}: its expression was changed in the document; read from the document")
        text, dialect, dialects = written(e)
        if text is None:
            self.notes.append(f"{where}: written only in the dialects {', '.join(dialects) or '(none)'}; not read")
            return
        try:
            tree = parse(text, dialect)
        except ExpressionError as err:
            self.notes.append(f"{where}: {err}; not read")
            return
        self._check(tree, where)
        try:
            entries = reader.read(name, tree, None if s is None else s.name)
        except (Refused, ExpressionError) as err:
            self.notes.append(f"{where}: {err}; not read")
            return
        entries[name] = self._words(entries[name], m, where, questions=True)
        self.measures |= entries

    def _fact(self, dataset: str) -> str:
        """The fact a dataset's metrics count: the extension's fact on its table, or a fact made for it, dated by the
        dataset's first time field (or the column `dates` gives)."""
        s = self._set(dataset)
        if self.ext is not None:
            for name, f in (self.ext.get("facts") or {}).items():
                if isinstance(f, dict) and f.get("table", name) == s.table and f.get("from") is None:
                    return str(name)
            raise Refused(f"{s.name} is no fact of the model in the extension (a dataset of events with a date)")
        if s.table not in self.facts:
            date = self.dates.get(s.name.lower()) or self._time(s)
            if date is None:
                self.facts[s.table] = {"table": s.table}
                linked = self._date_through(s)
                if linked is not None:
                    self.notes.append(
                        f"dataset {s.name} has no time field of its own: dated only through {linked[0]} ({linked[1]}), which the engine does not "
                        f"read as the fact's date (there is no date through a join); read as an undated fact (no period, cohort or calendar key of "
                        f"its own, though {linked[1]} of {linked[0]} breaks it down through the join); give a date column of its table with "
                        f"--date {s.name}=COLUMN or in a view to date it")
                else:
                    self.notes.append(
                        f"dataset {s.name} has no time field to date its rows by: read as an undated fact (its rows are on no day: no period, "
                        f"cohort, calendar key or window of its own); give a date column with --date {s.name}=COLUMN (from_osi(..., "
                        f"dates={{'{s.name}': COLUMN}})) or import it with --trust if its extension dates it")
            else:
                self.facts[s.table] = {"table": s.table, "date": date}
            if (caveat := _caveat(s.raw)) is not None:
                self.facts[s.table]["caveat"] = caveat
        return s.table

    def _date_through(self, s: _Set) -> tuple[str, str] | None:
        """A dataset with a time field that a relationship of this dataset reaches: its name and the time column."""
        for r in self.doc.get("relationships") or []:
            if not isinstance(r, dict) or str(r.get("from", "")).lower() != s.name.lower():
                continue
            to = self.sets.get(str(r.get("to", "")).lower())
            if to is None or to is s:
                continue
            if (time := self._time(to)) is not None:
                return to.name, time
        return None

    @staticmethod
    def _time(s: _Set) -> str | None:
        for f in s.fields.values():
            role = (f.raw.get("dimension") or {}).get("is_time")
            if (role is True or (role is None and f.raw.get("datatype") in TEMPORAL)) and s.plain(f.name):
                return s.plain(f.name)
        return None


def _has_ours(doc: dict[str, Any]) -> bool:
    """Does any object of the document carry this library's extension?"""
    def walk(v: Any) -> bool:
        if isinstance(v, dict):
            ext = v.get("nonportable_extensions")
            if isinstance(ext, list) and any(isinstance(e, dict) and e.get("vendor_name") == VENDOR for e in ext):
                return True
            return any(walk(x) for x in v.values())
        return isinstance(v, list) and any(walk(x) for x in v)
    return walk(doc)


def written(e: dict[str, Any]) -> tuple[str | None, str, list[str]]:
    """The text of an expression object this library reads, its dialect, and the dialects it has: the portable `sql`,
    else an OSSIE_SQL_2026, DUCKDB or ANSI_SQL entry (standard SQL, read as the portable language)."""
    dialects = {str(x.get("dialect")): str(x.get("expression")) for x in e.get("nonportable_dialects") or [] if isinstance(x, dict)}
    if e.get("sql"):
        return str(e["sql"]), OSSIE, list(dialects)
    for d, read in ((OSSIE, OSSIE), (DUCKDB, DUCKDB), (ANSI, OSSIE)):
        if d in dialects:
            return dialects[d], read, list(dialects)
    return None, OSSIE, list(dialects)


def _reserved(name: str) -> bool:
    n = name.lower()
    return n in RESERVED or n.startswith(RESERVED_PREFIXES)


def _instructions(raw: dict[str, Any]) -> str:
    """What the document tells an assistant about an object: the text of `ai_context`, or its `instructions`."""
    ctx = raw.get("ai_context")
    return str((ctx.get("instructions") if isinstance(ctx, dict) else ctx) or "").strip()


def _caveat(raw: dict[str, Any]) -> str | None:
    """The author's caveat among the instructions, written with its mark (write.py)."""
    text = _instructions(raw)
    return text[len(CAVEAT):].strip() or None if text.startswith(CAVEAT) else None


ORDER = ("name", "extends", "calendar", "tables", "entity", "facts", "dimensions", "measures", "funnels", "modifiers")


def _ordered(model: dict[str, Any]) -> None:
    """The sections in the order a model is usually written."""
    keys = sorted(model, key=lambda k: ORDER.index(k) if k in ORDER else len(ORDER))
    items = [(k, model.pop(k)) for k in keys]
    model.update(items)


def _clean_words(model: dict[str, Any], notes: list[str]) -> None:
    """Synonyms that name another measure or dimension, or are another's synonym, left out: a word names one thing."""
    owner = {n.lower(): f"{kind} {n}" for kind in ("measures", "dimensions") for n in model.get(kind) or {}}
    for kind in ("dimensions", "measures"):
        for name, entry in (model.get(kind) or {}).items():
            what, kept = f"{kind[:-1]} {name}", []
            for s in entry.get("synonyms") or []:
                if owner.setdefault(str(s).strip().lower(), what) == what:
                    kept.append(s)
                else:
                    notes.append(f"{what}: the synonym {s!r} also names {owner[str(s).strip().lower()]}; left out")
            if "synonyms" in entry:
                entry["synonyms"] = kept
                if not kept:
                    del entry["synonyms"]
