"""A model built on another: `extends`, `map` and `except`, and the packs that ship with the library.

    extends: shop                 # a pack (packs/shop.yaml), a file (base.yaml, relative to this one), or a list of them
    map:                          # the base's tables and columns as your tables call them
      orders: my_orders
      orders.amount: total_cents / 100.0
    except: {measures: [aov]}     # entries of the base left out
    measures:
      revenue: {description: net revenue}    # merged into the base's revenue, key by key

The bases are merged in order (a later one wins), then `except` leaves entries out, then `map` rewrites the rest for
this file's tables, then this file's own entries are merged in. Mappings merge key by key (an entry of a section, the
keys of an entry, `joins`, `steps`, a modifier's `filters`); lists and plain values are replaced. The result is the model
the file would be written by hand, and it is checked as one (docs/design/packs.md).
"""
from __future__ import annotations

import copy
import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from .expressions import parsed
from .formula import READ, FormulaError, fill, fill_tables, placeholders
from .model import ModelError, _at, _line
from .model.blank import read_yaml
from .model.joined import ALONE
from .model.neighbours import ORDER
from .model.objects import HIERARCHY_COLUMNS, TableQuery
from .model.pair import THIS
from .model.queries import query_of

PACKS = Path(__file__).with_name("packs")
KEYS = ("extends", "map", "except")
SECTIONS = ("tables", "facts", "dimensions", "measures", "funnels", "modifiers", "controls", "saved", "parameters")
ONE = {"tables": "table", "facts": "fact", "dimensions": "dimension", "measures": "measure", "funnels": "funnel",
       "modifiers": "modifier", "controls": "control", "saved": "saved request", "parameters": "parameter"}
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
FILLED = re.compile(r'"__d_([A-Za-z_][A-Za-z0-9_]*)"')


@dataclass(frozen=True, slots=True)
class Layer:
    """One file of a model and its bases: where an error found in the merged model is looked for."""
    path: str
    text: str


def packs() -> list[str]:
    """The names of the packs that ship with the library."""
    return sorted(p.stem for p in PACKS.glob("*.yaml"))


def _base_file(name: Any, here: Path | None) -> Path:
    """A pack by its name, or a file by its path relative to the extending file (to the current folder without one)."""
    if not isinstance(name, str) or not name.strip():
        raise ModelError("extends: expected the name of a pack or the path of a model file, or a list of them")
    name = name.strip()
    if name.endswith((".yaml", ".yml")) or "/" in name or "\\" in name:
        path = (here.parent if here else Path.cwd()) / name
        if not path.is_file():
            raise ModelError(f"extends: no file {path}")
        out: Path = path.resolve()
        return out
    if not IDENT.fullmatch(name) or not (PACKS / f"{name}.yaml").is_file():
        close = difflib.get_close_matches(name, packs(), n=1)
        raise ModelError(f"extends: no pack {name}" + (f", did you mean {close[0]}?" if close else "")
                          + f" (the packs: {', '.join(packs())}; a file of your own ends with .yaml)")
    return (PACKS / f"{name}.yaml").resolve()


def merge(base: Any, over: Any) -> Any:
    """`over` on top of `base`: mappings key by key, anything else replaced."""
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            out[k] = merge(base[k], v) if k in base else copy.deepcopy(v)
        return out
    return copy.deepcopy(over)


def _merged(base: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
    """`own` on top of `base`; a table's `private` is added to the base's, never in its place: a column hidden there would be shown without a word."""
    out: dict[str, Any] = merge(base, own)
    below = {t: v["private"] for t, v in _dict(base.get("tables")).items() if isinstance(v, dict) and isinstance(v.get("private"), list)}
    for t, v in _dict(out.get("tables")).items():
        if t in below and isinstance(v, dict) and isinstance(v.get("private"), list):
            v["private"] = [*below[t], *(c for c in v["private"] if c not in below[t])]
    return out


def resolve(raw: Any, path: Path | None = None, text: str | None = None, seen: tuple[Path, ...] = ()) -> tuple[Any, list[Layer], dict[str, str]]:
    """The model of a parsed file with its bases merged in, without `extends`, `map` and `except`; the files it is made
    of (bases first); and the entries `except` left out (name -> what removed it), for the hint of a later error.
    An error in this file's own `extends`, `map` or `except` says the file and the line."""
    layers = [Layer(str(path), text)] if path is not None and text is not None else []
    if not isinstance(raw, dict) or not any(k in raw for k in KEYS):
        return raw, layers, {}
    try:
        if raw.get("extends") is None:
            raise ModelError(f"{next(k for k in KEYS if k in raw)}: a model without `extends` has no base to "
                              f"{'map' if 'map' in raw else 'leave entries out of'}")
        names = raw["extends"] if isinstance(raw["extends"], list) else [raw["extends"]]
        if not names:
            raise ModelError("extends: an empty list; name a pack or a file")
        base: dict[str, Any] = {}
        below: list[Layer] = []
        removed: dict[str, str] = {}
        for name in names:
            file = _base_file(name, path)
            if file in seen or (path is not None and file == path.resolve()):
                chain = " -> ".join(p.name for p in (*seen, *([path.resolve()] if path else []), file))
                raise ModelError(f"extends: {name} extends this file again ({chain})")
            btext = file.read_text(encoding="utf-8")
            try:
                braw = read_yaml(btext)
            except yaml.YAMLError as e:
                raise ModelError(f"extends: {name}: {file} is not valid YAML: {getattr(e, 'problem', None) or e}") from e
            if not isinstance(braw, dict):
                raise ModelError(f"extends: {name}: {file} is not a model (a mapping of sections)")
            braw, blayers, bremoved = resolve(braw, file, btext, (*seen, *([path.resolve()] if path else [])))
            base = _merged(base, braw)
            below += [x for x in blayers if x not in below]
            removed |= bremoved
        base, out = _except(base, raw.get("except"))
        if raw.get("map") is not None:
            base, _ = apply_map(base, raw["map"])
        removed |= {n: f"except in {path or 'the model'}" for n in out}
        own = {k: v for k, v in raw.items() if k not in KEYS}
        _no_empty(own)
    except ModelError as e:
        raise _located(e, path, text) from None
    return _merged(base, own), [*below, *layers], removed


def _located(e: ModelError, path: Path | None, text: str | None) -> ModelError:
    if e.path or path is None or text is None:
        return e
    return _at(e, path, _line(text, str(e)))


def _no_empty(own: dict[str, Any]) -> None:
    """An entry written empty in an extending file is refused: removing one is said in `except`."""
    for section in SECTIONS:
        entries = own.get(section)
        if isinstance(entries, dict):
            for name, v in entries.items():
                if v is None:
                    raise ModelError(f"{ONE[section].split()[0]} {name}: empty; to leave the base's {name} out, write "
                                      f"except: {{{section}: [{name}]}}; to change it, give the keys that change")


def _except(base: dict[str, Any], spec: Any) -> tuple[dict[str, Any], list[str]]:
    """The base without the entries `except` names: {measures: [aov], dimensions: [country]}."""
    if spec is None:
        return base, []
    if not isinstance(spec, dict):
        raise ModelError(f"except: expected a mapping of sections to names ({{measures: [aov]}}), sections: {', '.join(SECTIONS)}")
    base, out = copy.deepcopy(base), []
    for section, names in spec.items():
        if section not in SECTIONS:
            close = difflib.get_close_matches(str(section), SECTIONS, n=1)
            raise ModelError(f"except: {section}: not a section of entries" + (f", did you mean {close[0]}?" if close else "")
                              + f" (it takes {', '.join(SECTIONS)})")
        names = [names] if isinstance(names, str) else names
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ModelError(f"except: {section}: expected a list of names")
        have = _dict(base.get(section))
        for n in names:
            if n not in have:
                close = difflib.get_close_matches(n, list(have), n=1)
                raise ModelError(f"except: {section}: the base has no {ONE[section]} {n}" + (f", did you mean {close[0]}?" if close else ""))
            del have[n]
            out.append(n)
    return base, out



def _dict(value: Any) -> dict[str, Any]:
    """The mapping itself (not a copy), or {} for anything else."""
    return value if isinstance(value, dict) else {}


# --- map ---------------------------------------------------------------------------------------------------------------

class _Mapper:
    """Rewrites a model for other tables and columns, and records every column each table is read for."""

    def __init__(self, raw: dict[str, Any], spec: dict[str, Any]):
        self.raw = raw
        tables = _dict(raw.get("tables"))
        self.roles = {t: v["table"] for t, v in tables.items() if isinstance(v, dict) and isinstance(v.get("table"), str) and v["table"] != t}
        facts = _dict(raw.get("facts"))
        self.fact_table = {f: (v.get("table") or f) for f, v in facts.items() if isinstance(v, dict)}
        derived = {f for f, v in facts.items() if isinstance(v, dict) and isinstance(v.get("changes"), dict)}   # a fact of changes: its table is derived
        self.computed: dict[str, set[str]] = {}     # a table -> the names its facts' rows have beside its columns (`previous`, `row_number`, sessions)
        for f, v in facts.items():
            for key in ("previous", "next", "row_number", "pairs", "sessions"):
                if isinstance(v, dict) and isinstance(v.get(key), dict):
                    self.computed.setdefault(self.fact_table[f], set()).update(str(n) for n in v[key])
            if isinstance(v, dict) and isinstance(v.get("counters"), dict):
                self.computed.setdefault(self.fact_table[f], set()).update(x for n in v["counters"] for x in (str(n), f"{n}_fell"))
        for t, v in tables.items():
            if isinstance(v, dict) and isinstance(v.get("columns"), dict):          # the names the model gives values of the table's rows
                self.computed.setdefault(t, set()).update(str(n) for n in v["columns"])
        entities = [e["table"] for e in map(_dict, (raw.get("entity"), *_dict(raw.get("entities")).values())) if isinstance(e.get("table"), str)]
        self.groups = {t: _dict(v["groups"]) for t, v in tables.items() if isinstance(v, dict) and isinstance(v.get("groups"), dict)}   # made of a fact's rows
        self.unions = {t: _dict(v["union"]) for t, v in tables.items() if isinstance(v, dict) and isinstance(v.get("union"), dict)}      # ... of several tables'
        self.queries = {t: query_of(t, v) for t, v in tables.items() if isinstance(v, dict) and v.get("sql") is not None}      # ... of a SELECT's
        self.made = {*self.groups, *self.unions, *self.queries}
        self.physical = list(dict.fromkeys([*(t for t in tables if t not in self.roles and t not in self.made), *(t for t in self.roles.values() if t not in self.made),
                                            *(t for t in entities if t not in self.made),
                                            *(t for f, t in self.fact_table.items() if f not in derived and t not in self.made),
                                            *(str(_dict(p).get("table", n)) for u in self.unions.values() for n, p in _dict(u.get("parts")).items() if str(_dict(p).get("table", n)) not in self.roles.keys() | self.made),
                                            *(h["closure"] for v in tables.values() if isinstance(h := _dict(v).get("hierarchy"), dict) and isinstance(h.get("closure"), str))]))
        self.tmap: dict[str, str] = {}
        self.cmap: dict[tuple[str, str], str] = {}
        self.reads: dict[str, dict[str, None]] = {t: {} for t in self.physical}
        for k, v in spec.items():
            what = f"map: {k}"
            if not isinstance(k, str) or not isinstance(v, str) or not v.strip():
                raise ModelError(f"{what}: expected `table: your table` or `table.column: your column or SQL`")
            t, dot, c = k.partition(".")
            self._known(t, what)
            if not dot:
                if not IDENT.fullmatch(v.strip()):
                    raise ModelError(f"{what}: a table maps to a table name, got {v!r}")
                self.tmap[t] = v.strip()
            elif not IDENT.fullmatch(c):
                raise ModelError(f"{what}: expected table.column")
            else:
                try:
                    parsed(v)
                except (ParseError, TokenError) as e:
                    raise ModelError(f"{what}: not valid SQL: {v!r}") from e
                self.cmap[(t, c)] = v.strip()
        renamed: dict[str, str] = {}
        for t in self.physical:
            new = self.tmap.get(t, t)
            if new in renamed:
                raise ModelError(f"map: {t}: {renamed[new]} and {t} would both be table {new}; the base keeps them apart")
            renamed[new] = t

    def _known(self, t: str, what: str) -> None:
        if t in self.roles:
            raise ModelError(f"{what}: {t} is a role of {self.roles[t]} (the same rows joined by another key); map {self.roles[t]}")
        if t not in self.physical:
            close = difflib.get_close_matches(t, self.physical, n=1)
            raise ModelError(f"{what}: the base reads no table {t}" + (f", did you mean {close[0]}?" if close else "")
                              + f" (it reads {', '.join(self.physical)})")

    def table(self, t: Any) -> Any:
        """A model table's new name: a physical table as mapped, a role keeps its name."""
        return t if not isinstance(t, str) or t in self.roles else self.tmap.get(t, t)

    def source(self, t: Any) -> str | None:
        return self.roles.get(t, t) if isinstance(t, str) else None

    def column(self, t: str | None, c: Any, what: str) -> Any:
        """A column read as a name (a key, a date): it maps to a column."""
        if t is None or not isinstance(c, str) or c in self.computed.get(t, ()) or ALONE.fullmatch(c.strip()):       # a {dimension}: a value through a join
            return c
        self.reads.setdefault(t, {})[c] = None
        new = self.cmap.get((t, c), c)
        if not IDENT.fullmatch(new):
            raise ModelError(f"map: {t}.{c}: {what} reads it as a column (a key or a date), so it maps to a column name, not to SQL")
        return new

    def columns(self, t: str | None, cs: Any, what: str) -> Any:
        """A column read as a name, or a list of them."""
        return [self.column(t, c, what) for c in cs] if isinstance(cs, list) else self.column(t, cs, what)

    def entity(self, e: Any, what: str) -> None:
        """The columns and tables of `entity`, or of one of `entities`, as mapped."""
        if not isinstance(e, dict):
            return
        t = e.get("table")
        anchors = _dict(e.get("anchors"))
        for k in ("key", "anchor"):
            if k in e and not (k == "anchor" and e[k] in anchors):      # the anchor may be a name of `anchors`, not a column
                e[k] = self.column(t, e[k], f"{what}: {k}")
        if anchors:
            e["anchors"] = {n: self.column(t, c, f"{what}: anchors.{n}") for n, c in anchors.items()}
        if isinstance(e.get("joins"), dict):
            e["joins"] = {self.table(j): self.column(t, c, f"{what}: joins.{j}") for j, c in e["joins"].items()}
        e["table"] = self.table(t)

    def moment(self, t: str | None, text: Any) -> Any:
        """A fact's `date` or `time`, a column or SQL: a column named alone maps to a column or to SQL, as it is written."""
        if t is None or not isinstance(text, str) or not IDENT.fullmatch(text):
            return self.sql(t, text)
        self.reads.setdefault(t, {})[text] = None
        return self.cmap.get((t, text), text)

    def sql(self, t: str | None, text: Any) -> Any:
        """An expression over table t, its columns as mapped (an expression mapped to SQL goes in parentheses)."""
        if t is None or not isinstance(text, (str, int, float)) or isinstance(text, bool):
            return text
        text = str(text)
        try:
            tree = parsed(fill(text, lambda d: f'"__d_{d}"'))
        except (FormulaError, ParseError, TokenError):
            return text                      # the model's own check says what is wrong with it, at its line
        changed = False
        model_name = self.table(t)

        def put(node: exp.Expr) -> exp.Expr:
            nonlocal changed
            if (not isinstance(node, exp.Column) or not node.name or node.name.startswith("__d_") or node.name in HIERARCHY_COLUMNS or node.table not in ("", THIS, t)
                    or (not node.table and node.name in self.computed.get(t, ()))):
                return node
            self.reads.setdefault(t, {})[node.name] = None
            new = self.cmap.get((t, node.name))
            if new is None and (node.table in ("", THIS) or model_name == t):
                return node
            changed = True
            if new is None:
                return exp.column(node.this.copy(), table=exp.to_identifier(model_name))
            if IDENT.fullmatch(new):
                return exp.column(new, table=exp.to_identifier(THIS if node.table == THIS else model_name) if node.table else None)
            if node.table == THIS:
                raise ModelError(f"map: {t}.{node.name}: the pairs of its fact read it on the row itself ({THIS}.{node.name}), so it maps to a column name, not to SQL")
            return exp.Paren(this=parsed(new))
        tree = tree.transform(put)
        return FILLED.sub(r"{\1}", tree.sql(dialect=READ)) if changed else text

    def grouped(self, t: str, g: dict[str, Any]) -> dict[str, Any]:
        """A table of groups: what it reads of the source fact's table, mapped; its own columns keep their names, but the
        key's, which takes the source's new one wherever the model reads it (`cmap`, filled before the rest is mapped)."""
        src, out = self.fact_table.get(g.get("of", "")), dict(g)
        if "per" in g:
            per = [self.column(src, c, f"table {t}: groups.per") for c in (g["per"] if isinstance(g["per"], list) else [g["per"]])]
            out["per"] = per if isinstance(g["per"], list) else per[0]
        if "where" in g:
            out["where"] = self.sql(src, g["where"])
        if "order" in g:
            out["order"] = self.ordered(src, g["order"])
        if isinstance(g.get("columns"), dict):
            out["columns"] = {n: {**c, **({"expr": self.sql(src, c.get("expr", n))} if "expr" in c or c.get("agg") not in ("count", "end") else {}),
                                  **({"where": self.sql(src, c["where"])} if "where" in c else {})} if isinstance(c, dict) else c for n, c in g["columns"].items()}
        return out

    def ordered(self, t: str | None, ties: Any) -> Any:
        """`ties` (`order` of a table of groups): SQL or a list of them, each maybe followed by desc, its columns as mapped."""
        def one(x: Any) -> Any:
            m = ORDER.fullmatch(x) if isinstance(x, str) else None
            return x if m is None else self.sql(t, m[1]) + (f" {m[2]}" if m[2] else "")
        return [one(x) for x in ties] if isinstance(ties, list) else one(ties)

    def united(self, u: dict[str, Any]) -> dict[str, Any]:
        """A union: its columns keep their names, what each part reads of its table is mapped (a column of the same name too)."""
        names = [c for c in u["columns"] if isinstance(c, str)] if isinstance(u.get("columns"), list) else []
        of = {}
        for n, p in _dict(u.get("parts")).items():
            t = _dict(p).get("table", n)
            given = {**{c: c for c in names}, **_dict(_dict(p).get("columns"))}
            sql = {c: None if x is None else self.sql(self.source(t), x) for c, x in given.items()}
            of[n] = {**_dict(p), "table": self.table(t), "columns": {c: x for c, x in sql.items() if x != c or c not in names}}
            if "where" in _dict(p):
                of[n]["where"] = self.sql(self.source(t), p["where"])
        return {**u, "parts": of}

    def queried(self, name: str, q: TableQuery) -> str:
        """A table given by SQL: the tables it reads take their new names, its own columns keep theirs."""
        if moved := sorted({t for t, _ in self.cmap} & {self.source(t) for t in q.reads}):
            raise ModelError(f"map: {moved[0]}: the base's table {name} reads it in SQL, whose columns a map cannot rewrite; leave the table out "
                             f"(except: {{tables: [{name}]}}) and write it for your tables")
        return fill_tables(q.sql, lambda t: "{" + str(self.table(t)) + "}")

    def changes(self, name: str, f: dict[str, Any]) -> None:
        """A fact of changes: its key, values and `where` read the source fact's table, mapped as it is; the derived table
        keeps the values' names, and its key column takes the key's new name (in `joins` and `previous_per` too)."""
        ch = f["changes"] = dict(f["changes"])
        src = self.fact_table.get(ch.get("of", ""))
        key = ch.get("key")
        new_key = self.column(src, key, f"fact {name}: changes.key")
        ch["key"] = new_key
        if isinstance(ch.get("value"), str):
            mapped = self.sql(src, ch["value"])
            ch["value"] = ch["value"] if mapped == ch["value"] else {ch["value"]: mapped}
        elif isinstance(ch.get("value"), dict):
            ch["value"] = {n: self.sql(src, e) for n, e in ch["value"].items()}
        if "where" in ch:
            ch["where"] = self.sql(src, ch["where"])
        if isinstance(f.get("joins"), dict):
            f["joins"] = {self.table(j): new_key if c == key else c for j, c in f["joins"].items()}
        def renamed(keys: Any) -> Any:
            return [new_key if c == key else c for c in keys] if isinstance(keys, list) else new_key if keys == key else keys
        if "previous_per" in f:
            f["previous_per"] = renamed(f["previous_per"])
        if isinstance(f.get("row_number"), dict):
            f["row_number"] = {n: {**e, "per": renamed(e.get("per"))} if isinstance(e, dict) else renamed(e) for n, e in f["row_number"].items()}

    def run(self) -> dict[str, Any]:
        raw = copy.deepcopy(self.raw)
        made = {t: self.grouped(t, g) for t, g in self.groups.items()}
        for name, g in made.items():
            old, new = self.groups[name].get("per"), g.get("per")
            for was, now in zip(old if isinstance(old, list) else [old], new if isinstance(new, list) else [new]):
                if was != now:
                    self.cmap[(name, str(was))] = str(now)
        if isinstance(raw.get("tables"), dict):
            out = {}
            for t, v in raw["tables"].items():
                if isinstance(v, dict):
                    v = dict(v)
                    if t in made:
                        v["groups"] = made[t]
                    if t in self.unions:
                        v["union"] = self.united(self.unions[t])
                    if t in self.queries:
                        v["sql"] = self.queried(t, self.queries[t])
                    if t in self.roles:
                        v["table"] = self.tmap.get(self.roles[t], self.roles[t])
                    if isinstance(v.get("hierarchy"), dict):     # `parent` a column of the nodes' table, the others of the closure's
                        h = v["hierarchy"]
                        what = f"table {t}: hierarchy"
                        v["hierarchy"] = {k: self.table(c) if k == "closure" else c if k == "max_levels" else
                                          self.column(self.source(t if k == "parent" else h.get("closure")), c, f"{what}.{k}") for k, c in h.items()}
                    for k in ("key", "bridge"):
                        if k in v:
                            if k == "bridge" and isinstance(v[k], dict):
                                b = dict(v[k])
                                if "column" in b:
                                    b["column"] = self.column(self.source(t), b["column"], f"table {t}: bridge.column")
                                if "weight" in b:
                                    b["weight"] = self.column(self.source(t), b["weight"], f"table {t}: bridge.weight")
                                v[k] = b
                            else:
                                v[k] = self.column(self.source(t), v[k], f"table {t}: {k}")
                    if isinstance(v.get("columns"), dict):       # their own names stay
                        v["columns"] = {n: self.sql(t, x) for n, x in v["columns"].items()}
                    if isinstance(v.get("zoned"), list):         # the columns that hold instants
                        v["zoned"] = [self.column(self.source(t), c, f"table {t}: zoned") for c in v["zoned"]]
                    if isinstance(v.get("zone"), dict):          # the columns on clocks of their own, each with SQL of its zone
                        v["zone"] = {self.column(self.source(t), c, f"table {t}: zone"): self.moment(self.source(t), z) for c, z in v["zone"].items()}
                    if isinstance(v.get("missing"), dict):       # the columns with codes of missing answers
                        v["missing"] = {self.column(self.source(t), c, f"table {t}: missing"): codes for c, codes in v["missing"].items()}
                    if isinstance(v.get("private"), list):       # the columns no request may read
                        v["private"] = [self.column(self.source(t), c, f"table {t}: private") for c in v["private"]]
                    if isinstance(v.get("joins"), dict):         # the joining table's columns that hold the other tables' keys
                        v["joins"] = {self.table(j): self.column(self.source(t), c, f"table {t}: joins.{j}") for j, c in v["joins"].items()}
                    if v.get("source") == t:
                        v["source"] = self.table(t)
                out[self.table(t)] = v
            raw["tables"] = out
        self.entity(raw.get("entity"), "entity")
        for n, e in _dict(raw.get("entities")).items():
            self.entity(e, f"entities: {n}")
        for name, f in (raw.get("facts") or {}).items() if isinstance(raw.get("facts"), dict) else ():
            if not isinstance(f, dict):
                continue
            if isinstance(f.get("changes"), dict):
                self.changes(name, f)
                continue
            t = self.fact_table[name]
            for k in ("entity", "until_next"):
                if k in f:
                    f[k] = self.column(t, f[k], f"fact {name}: {k}")
            for k in ("date", "time"):
                if k in f:
                    f[k] = self.moment(t, f[k])
            for k in ("from", "to", "last_day", "latest_end"):
                if k in f:
                    f[k] = self.sql(t, f[k])
            if isinstance(f.get("dates"), dict):           # other dates of a row, read as the fact's date is
                f["dates"] = {n: self.moment(t, c) for n, c in f["dates"].items()}
            for key in ("previous", "next"):          # the columns read in the entity's previous (next) row
                if isinstance(f.get(key), dict):
                    f[key] = {n: {**e, **{k: self.sql(t, e[k]) for k in ("expr", "where") if k in e}} if isinstance(e, dict) else self.sql(t, e) for n, e in f[key].items()}
            if isinstance(f.get("row_number"), dict):
                f["row_number"] = {n: {**e, "per": self.columns(t, e.get("per"), f"fact {name}: row_number.{n}"), **({"where": self.sql(t, e["where"])} if "where" in e else {})}
                                   if isinstance(e, dict) else self.columns(t, e, f"fact {name}: row_number.{n}") for n, e in f["row_number"].items()}
            if "previous_per" in f:
                f["previous_per"] = self.columns(t, f["previous_per"], f"fact {name}: previous_per")
            if isinstance(f.get("pairs"), dict):          # the other row's columns and the row's own (this.column)
                f["pairs"] = {n: {**e, **{k: self.sql(t, e[k]) for k in ("expr", "where") if k in e}} if isinstance(e, dict) else e for n, e in f["pairs"].items()}
            if isinstance(f.get("counters"), dict):
                f["counters"] = {n: {**c, "of": self.sql(t, c["of"])} if isinstance(c, dict) and "of" in c else c for n, c in f["counters"].items()}
            if "ties" in f:
                f["ties"] = self.ordered(t, f["ties"])
            if isinstance(f.get("entities"), dict):
                f["entities"] = {n: self.column(t, c, f"fact {name}: entities.{n}") for n, c in f["entities"].items()}
            if isinstance(f.get("joins"), dict):
                f["joins"] = {self.table(j): self.column(t, c, f"fact {name}: joins.{j}") for j, c in f["joins"].items()}
            if never := f.get("not_null"):
                f["not_null"] = [self.column(t, c, f"fact {name}: not_null") for c in ([never] if isinstance(never, str) else never)]
            if isinstance(f.get("stored_totals"), dict):
                f["stored_totals"] = {self.column(t, c, f"fact {name}: stored_totals"): x for c, x in f["stored_totals"].items()}
            if ones := f.get("needs_one"):
                f["needs_one"] = [self.column(t, c, f"fact {name}: needs_one") for c in ([ones] if isinstance(ones, str) else ones)]
            if isinstance(v := f.get("versions"), dict):     # the columns of a record and of its versions
                def told(k: str, c: Any, t: str = t, name: str = name) -> Any:       # `version` and `per` may be SQL, as a date
                    return self.moment(t, c) if k in ("version", "per") else self.column(t, c, f"fact {name}: versions.{k}")
                f["versions"] = {k: c if k not in ("version", "per", "lines") else [told(k, x) for x in c] if isinstance(c, list) else told(k, c) for k, c in v.items()}
            if isinstance(f.get("sessions"), dict):          # the column whose rows make sessions, and which do; the sessions' own names stay
                f["sessions"] = {n: {**s, **({"per": self.column(t, s["per"], f"fact {name}: sessions.{n}")} if "per" in s else {}),
                                     **({"where": self.sql(t, s["where"])} if "where" in s else {})} if isinstance(s, dict) else s
                                 for n, s in f["sessions"].items()}
            f["table"] = self.table(t)
        for name, d in (raw.get("dimensions") or {}).items() if isinstance(raw.get("dimensions"), dict) else ():
            if not isinstance(d, dict) or "measure" in d:
                continue
            # a dimension of a state reads its fact's table, or the table it names in `table`
            t = self.fact_table.get(d["fact"]) if "fact" in d and "table" not in d else self.source(d.get("table"))
            expr = d.get("expr", name)
            if (new := self.sql(t, expr)) != expr or "expr" in d:
                d["expr"] = new
            if "table" in d:
                d["table"] = self.table(d["table"])
            if "take" in d and "where" in d:              # the condition of the first or last value: SQL on the fact's own table
                d["where"] = self.sql(self.fact_table.get(d.get("fact", "")), d["where"])
            if "take" in d and "ties" in d:                # the order of one moment's rows: SQL on the fact's own table
                d["ties"] = self.ordered(self.fact_table.get(d.get("fact", "")), d["ties"])
        for m in (raw.get("measures") or {}).values() if isinstance(raw.get("measures"), dict) else ():
            if isinstance(m, dict) and "of" not in m and "per" not in m and ("agg" in m or "fact" in m):
                t = self.fact_table.get(m.get("fact", ""))
                for k in ("expr", "where"):
                    if k in m:
                        m[k] = self.sql(t, m[k])
        for f in (raw.get("funnels") or {}).values() if isinstance(raw.get("funnels"), dict) else ():
            if isinstance(f, dict) and isinstance(f.get("steps"), dict):
                t = self.fact_table.get(f.get("fact", ""))
                f["steps"] = {s: self.sql(t, c) for s, c in f["steps"].items()}
        for name, c in (raw.get("controls") or {}).items() if isinstance(raw.get("controls"), dict) else ():
            if isinstance(c, dict) and isinstance(c.get("sql"), str):
                read = [self.source(t) for _, _, t in placeholders(c["sql"])]
                if moved := sorted({t for t, _ in self.cmap} & set(read)):
                    raise ModelError(f"map: {moved[0]}: the base's control {name} reads it in SQL written by hand, which a map cannot "
                                      f"rewrite; leave it out (except: {{controls: [{name}]}}) and write it for your tables")
                c["sql"] = fill_tables(c["sql"], lambda t: "{" + str(self.table(t)) + "}")
        for t, c in self.cmap:
            if c not in self.reads.get(t, {}) and t not in self.made:
                have = list(self.reads.get(t, {}))
                close = difflib.get_close_matches(c, have, n=1)
                raise ModelError(f"map: {t}.{c}: the base reads no column {c} of {t}" + (f", did you mean {close[0]}?" if close else "")
                                  + f" (it reads {', '.join(have) or 'none'})")
        return raw


def apply_map(raw: dict[str, Any], spec: Any) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """The model for other tables and columns, and the columns of each table the base reads (its placeholders)."""
    if not isinstance(spec, dict):
        raise ModelError("map: expected a mapping: {orders: my_orders, orders.amount: total}")
    m = _Mapper(raw, spec)
    out = m.run()
    return out, {t: list(cs) for t, cs in m.reads.items() if t not in m.made}


def inputs(name: str) -> tuple[str, dict[str, list[str]]]:
    """The tables and columns a pack (or a model file) reads: what a `map` may rename. Returns its `extends` value too."""
    file = _base_file(name, None)
    raw, _, _ = resolve(yaml.safe_load(file.read_text(encoding="utf-8")), file, file.read_text(encoding="utf-8"))
    _, reads = apply_map(raw, {})
    return (name if file.parent == PACKS.resolve() else str(file)), reads


def skeleton(name: str) -> str:
    """The start of a model built on a pack: `extends` and a `map` of every table and column it reads, as they are."""
    ext, reads = inputs(name)
    lines = ["# a model built on a pack: map the tables and columns your tables call otherwise, delete the lines that stay",
             f"extends: {ext}", "map:"]
    for t, cs in reads.items():
        lines.append(f"  {t}: {t}")
        lines += [f"  {t}.{c}: {c}" for c in cs]
    return "\n".join(lines) + "\n"
