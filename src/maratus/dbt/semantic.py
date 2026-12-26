"""The semantic models and metrics of a dbt project (MetricFlow's) as facts, dimensions and measures of a model."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlglot import exp

from ..osi.ident import ident
from .filters import Unsaid, condition, sql_of, tree_of
from .manifest import Link, Project, Relation, mappings, plain, sub

AGGS = {"sum": "sum", "min": "min", "max": "max", "average": "avg", "count_distinct": "count_distinct", "count": "count", "median": "median"}
UNITS = ("day", "week", "month", "quarter", "year")


@dataclass(slots=True)
class Semantic:
    """A semantic model on a table of the project."""
    name: str
    relation: Relation
    raw: dict[str, Any]
    entities: dict[str, tuple[str, str | None]] = field(default_factory=dict)        # name -> (type, its column; None: SQL)
    times: dict[str, str] = field(default_factory=dict)                              # time dimension -> its SQL
    default: str | None = None                                                      # the time dimension its measures follow


@dataclass(frozen=True, slots=True)
class Counted:
    """What a simple metric aggregates: a measure of a semantic model (before dbt 1.12), or its own `agg` over one."""
    of: Semantic
    raw: dict[str, Any]
    name: str


class Metrics:
    """Reads the semantic part of a project into the sections of a model: `facts`, `dimensions`, `measures`, `modifiers`."""

    def __init__(self, project: Project):
        self.p, self.notes = project, project.notes
        self.facts: dict[str, dict[str, Any]] = {}
        self.dimensions: dict[str, dict[str, Any]] = {}
        self.measures: dict[str, dict[str, Any]] = {}
        self.modifiers: dict[str, dict[str, Any]] = {}
        self.named: dict[tuple[str, str], str] = {}               # (semantic model, dimension) -> the model's name
        self.models: dict[str, Semantic] = {}
        for raw in mappings(project.raw.get("semantic_models")):
            self._semantic(raw)
        self._entity_links()

    def read(self) -> None:
        """After the joins are settled: a filter names a dimension of a table its fact reaches."""
        for s in self.models.values():
            self._dimensions(s)
        used: set[tuple[str, str]] = set()
        metrics = mappings(self.p.raw.get("metrics"))
        for x in metrics:
            name = ident(str(x.get("name")))
            try:
                self.measures[name] = self._metric(name, x, used) | _said(x)
            except Unsaid as e:
                self.notes.append(f"metric {x.get('name')}: {e}; not read")
        for s in self.models.values():
            for m in mappings(s.raw.get("measures")):
                if (s.name, str(m.get("name"))) not in used and (name := ident(str(m.get("name")))) not in self.measures:
                    try:
                        self.measures[name] = self._base(Counted(s, m, str(m.get("name")))) | _said(m)
                    except Unsaid as e:
                        self.notes.append(f"measure {s.name}.{m.get('name')}: {e}; not read")

    # semantic models

    def _semantic(self, raw: dict[str, Any]) -> None:
        name = str(raw.get("name"))
        ids = [i for i in sub(raw, "depends_on").get("nodes") or [] if i in self.p.relations]
        if not ids:
            self.notes.append(f"semantic model {name}: its table is no model of the project; not read")
            return
        s = self.models[name] = Semantic(name, self.p.relations[ids[0]], raw)
        for e in mappings(raw.get("entities")):
            text = str(e.get("expr") or e.get("name"))
            s.entities[str(e.get("name"))] = (str(e.get("type")), text if plain(text) else None)
            if e.get("type") == "primary" and plain(text):
                if text not in (*s.relation.primary, *s.relation.unique):
                    self.notes.append(f"table {s.relation.table}: {text} is its key by the semantic model {name} (its primary entity {e.get('name')}); no test says it is unique")
                s.relation.primary.append(text)
        if any(sub(sub(d, "type_params"), "validity_params") for d in mappings(raw.get("dimensions"))):
            self.notes.append(f"semantic model {name}: its rows hold from a start to an end (`validity_params`), several per {', '.join(s.entities) or 'key'}: "
                              "say it as a fact of intervals (`from`, `to`) and a dimension of its state")
            s.relation.primary.clear()

    def _entity_links(self) -> None:
        """A foreign entity joins the table whose primary (or unique) entity has its name."""
        for s in self.models.values():
            for name, (kind, column) in s.entities.items():
                if kind != "foreign":
                    continue
                homes = [(o, o.entities[name][1]) for o in self.models.values() if o.relation is not s.relation and o.entities.get(name, ("",))[0] in ("primary", "unique")]
                if not homes:
                    continue
                if column is None:
                    self.notes.append(f"semantic model {s.name}: the entity {name} is SQL, and a join goes by a column: give it a name in `columns` of table {s.relation.table}; not read")
                    continue
                self.p.links += [Link(s.relation.id, column, o.relation.id, key, f"the entity {name}") for o, key in homes if key is not None]

    def _dimensions(self, s: Semantic) -> None:
        counts = bool(s.raw.get("measures")) or any(sub(sub(x, "type_params"), "metric_aggregation_params").get("semantic_model") == s.name for x in mappings(self.p.raw.get("metrics")))
        for d in mappings(s.raw.get("dimensions")):
            name = str(d.get("name"))
            try:
                sql = sql_of(str(d.get("expr") or name), self.p.dialect)
            except Unsaid as e:
                self.notes.append(f"dimension {s.name}.{name}: {e}; not read")
                continue
            if d.get("type") == "time":
                s.times[name] = sql
                if counts:                 # a date of the fact's rows: `date` or one of `dates`
                    if (grain := sub(d, "type_params").get("time_granularity")) not in (None, *UNITS[:1], "hour", "minute", "second"):
                        self.notes.append(f"fact {ident(s.name)}: {name} is kept to the {grain}; if a row stands for the whole {grain}, say `grain: {grain}`")
                    continue
            taken = ident(name) in self.dimensions
            own = self.named[s.name, name] = ident(f"{s.name}_{name}" if taken else name)
            values, closed = s.relation.values.get(sql, ([], False))
            self.dimensions[own] = {"table": s.relation.table, **({"expr": sql} if sql != own else {}), **({"type": "date"} if d.get("type") == "time" else {}),
                                    **({"values" if closed else "examples": list(values)} if values else {}), **_said(d)}
        if counts:
            self._fact(s)

    def _fact(self, s: Semantic) -> None:
        default = sub(s.raw, "defaults").get("agg_time_dimension")
        s.default = default if default in s.times else next(iter(s.times)) if len(s.times) == 1 else None
        name = ident(s.name)
        fact: dict[str, Any] = {"table": s.relation.table} if name != s.relation.table else {}
        if s.default is not None:
            fact["date"] = s.times[s.default]
            fact |= {"dates": others} if (others := {ident(n): sql for n, sql in s.times.items() if n != s.default}) else {}
        else:
            self.notes.append(f"fact {name}: " + (f"which of {', '.join(s.times)} dates its rows is not said: write it in `date`" if s.times else "no time dimension: its measures have no months"))
        self.facts[name] = fact

    # metrics

    def _metric(self, name: str, x: dict[str, Any], used: set[tuple[str, str]]) -> dict[str, Any]:
        params = sub(x, "type_params")
        match x.get("type"):
            case "simple":
                counted = self._counted(x, params)
                where = [w for spec in (x.get("filter"), sub(params, "measure").get("filter")) if (w := self._where(spec, counted.of))]
                out = self._base(counted, where)
                if not where:                      # the measure itself, under the metric's name
                    used.add((counted.of.name, counted.name))
                return out
            case "ratio":
                return {"expr": f"{self._input(name, x, sub(params, 'numerator'))} / {self._input(name, x, sub(params, 'denominator'))}"}
            case "derived":
                return {"expr": self._derived(name, x, params)}
            case "cumulative":
                return {"expr": self._cumulative(name, x, params)}
            case "conversion":
                raise Unsaid("a conversion within a window: a funnel says it (`funnels`: two steps, `within`), and its second step over the first is the rate")
            case kind:
                raise Unsaid(f"a metric of type {kind}")

    def _counted(self, x: dict[str, Any], params: dict[str, Any]) -> Counted:
        own = sub(params, "metric_aggregation_params")
        if own:
            s = self.models.get(str(own.get("semantic_model")))
            if s is None:
                raise Unsaid(f"counts the semantic model {own.get('semantic_model')}, which is not read")
            return Counted(s, {**own, "expr": params.get("expr") or x.get("name")}, str(x.get("name")))
        name = str(sub(params, "measure").get("name"))
        for s in self.models.values():
            if m := next((m for m in mappings(s.raw.get("measures")) if m.get("name") == name), None):
                return Counted(s, m, name)
        raise Unsaid(f"counts the measure {name}, which no semantic model read has")

    def _base(self, c: Counted, where: list[str] | None = None) -> dict[str, Any]:
        m, agg = c.raw, str(c.raw.get("agg"))
        if other := sub(m, "non_additive_dimension"):
            raise Unsaid(f"a level, taken on the {'first' if other.get('window_choice') == 'min' else 'last'} {other.get('name')} of a period and not added up over it: say its rows as a fact of "
                         "intervals and the measure with `read: closing`")
        text = str(m.get("expr") if m.get("expr") is not None else m.get("name"))
        out: dict[str, Any] = {"fact": ident(c.of.name)}
        if (follows := m.get("agg_time_dimension")) is not None and follows != c.of.default:
            if follows not in c.of.times:
                raise Unsaid(f"follows {follows}, no time dimension of {c.of.name}")
            out["date"] = ident(str(follows))
        if agg == "sum_boolean":
            out |= {"agg": "sum", "expr": f"CASE WHEN {sql_of(text, self.p.dialect)} THEN 1 ELSE 0 END"}
        elif agg == "percentile":
            q = sub(m, "agg_params")
            if q.get("use_discrete_percentile") or not isinstance(q.get("percentile"), (int, float)):
                raise Unsaid("a discrete percentile, a value of a row: `quantile(q)` lies between two" if q.get("use_discrete_percentile") else "a percentile without its number")
            out |= {"agg": f"quantile({q['percentile']})", "expr": sql_of(text, self.p.dialect)}
        elif agg not in AGGS:
            raise Unsaid(f"the aggregate {agg}")
        elif agg == "count" and text.strip() in ("1", "*"):
            out["agg"] = "count"
        else:
            out |= {"agg": AGGS[agg], "expr": sql_of(text, self.p.dialect)}
        return out | ({"where": " AND ".join(f"({w})" for w in where) if len(where) > 1 else where[0]} if where else {})

    def _where(self, spec: Any, s: Semantic | None) -> str | None:
        return condition(spec, self.p.dialect, lambda path: self._dimension(path, s))

    def _dimension(self, path: str, s: Semantic | None) -> str:
        """`order__status`, `customer__country`: the dimension of the semantic model whose key the last entity is, a role's by its own name."""
        *entities, name = path.split("__")
        found = [o for o in self.models.values() if (o.name, name) in self.named and entities
                 and (o.entities.get(entities[-1], ("",))[0] in ("primary", "unique") or o.raw.get("primary_entity") == entities[-1])]
        if s is not None and s in found:
            found = [s]
        if len(found) != 1:
            raise Unsaid(f"its filter reads {path}, {'the dimension of several semantic models' if found else 'no dimension read of a semantic model'}")
        return self.named[found[0].name, name]

    def _input(self, name: str, x: dict[str, Any], given: dict[str, Any]) -> str:
        """An input of a ratio or a formula: a measure, with the filters on the metric and on the input as modifiers, moved by its offset."""
        ref = ident(str(given.get("name")))
        if ref not in self.measures and not any(ident(str(m.get("name"))) == ref for m in mappings(self.p.raw.get("metrics"))):
            raise Unsaid(f"reads {given.get('name')}, no metric of the project")
        for spec, own in ((x.get("filter"), f"{name}_only"), (given.get("filter"), f"{name}_{ident(str(given.get('alias') or given.get('name')))}_only")):
            if (where := self._where(spec, None)) is not None:
                self.modifiers[own] = {"where": where, "description": f"the filter of the metric {name}"}
                ref += f"@{own}"
        if given.get("offset_to_grain"):
            raise Unsaid(f"reads {given.get('name')} at the start of the {given['offset_to_grain']} (`offset_to_grain`)")
        if window := sub(given, "offset_window"):
            ref += f"@shift(-{int(window.get('count') or 0)}, {_unit(window)})"
        return ref

    def _derived(self, name: str, x: dict[str, Any], params: dict[str, Any]) -> str:
        inputs = {str(m.get("alias") or m.get("name")).lower(): self._input(name, x, m) for m in mappings(params.get("metrics"))}
        tree = tree_of(str(params.get("expr") or ""), self.p.dialect)
        for c in list(tree.find_all(exp.Column)):
            if c.name.lower() not in inputs:
                raise Unsaid(f"its formula reads {c.name}, none of its metrics")
        text = tree.transform(lambda n: exp.column(exp.to_identifier(f"in__{list(inputs).index(n.name.lower())}")) if isinstance(n, exp.Column) else n).sql("duckdb")
        for j in reversed(range(len(inputs))):
            text = text.replace(f"in__{j}", list(inputs.values())[j])
        return text

    def _cumulative(self, name: str, x: dict[str, Any], params: dict[str, Any]) -> str:
        own = sub(params, "cumulative_type_params")
        window, grain = sub(own, "window") or sub(params, "window"), own.get("grain_to_date") or params.get("grain_to_date")
        if metric := sub(own, "metric"):
            ref = self._input(name, x, metric)
        else:
            c = self._counted(x, params)
            ref = f"{name}_of"
            self.measures[ref] = self._base(c, [w for w in (self._where(x.get("filter"), c.of),) if w]) | {"description": f"what {name} adds up"}
        if own.get("period_agg", "first") != "last":
            self.notes.append(f"metric {name}: by a key coarser than a day dbt takes the window of the period's {'first day' if own.get('period_agg', 'first') == 'first' else 'days, averaged'}, "
                              "and a window here ends on the period's last day")
        if window:
            return f"{ref}@last({int(window.get('count') or 0)}, {_unit(window)})"
        return f"{ref}@to_date({_unit({'granularity': grain})})" if grain else f"{ref}@to_date"


def _unit(window: dict[str, Any]) -> str:
    unit = str(window.get("granularity")).lower().removesuffix("s")
    if unit not in UNITS:
        raise Unsaid(f"a window of {window.get('granularity')}")
    return unit


def _said(x: dict[str, Any]) -> dict[str, str]:
    """What the project says of it in words: the description, else a label that is more than its name."""
    label = str(x.get("label") or "").strip()
    text = str(x.get("description") or "").strip() or (label if ident(label).lower() != ident(str(x.get("name"))).lower() else "")
    return {"description": " ".join(text.split())} if text else {}


