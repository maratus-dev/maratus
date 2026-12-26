"""SQL checks of an untrusted extension.

Expressions, formulas and a control's whole SELECT are parsed by sqlglot and checked against the same list as a field
or a metric (sql.ALLOWED); placeholders become plain columns before parsing and are restored in the canonical SQL
written back."""
from __future__ import annotations

import re
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from ..formula import FormulaError, parse_formula, placeholders
from ..model import ModelError
from ..model.sources import table_name
from .sql import ALLOWED, ALLOWED_CALLS, DUCKDB, ExpressionError, _named, checked, parse

PH = re.compile(r"__maratus_ph_([A-Za-z_][A-Za-z0-9_]*)")
TABLE_PH = re.compile(r"__maratus_table_([A-Za-z_][A-Za-z0-9_]*)")
REF = re.compile(r"\b__ref(\d+)\b")
WORDS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ORDER = re.compile(r"(?is)\s*(.+?)(?:\s+(asc|desc))?\s*")
QUERY_NODES = frozenset({
    exp.Select, exp.From, exp.Join, exp.Where, exp.Group, exp.Having, exp.Order, exp.Ordered, exp.Limit, exp.Offset,
    exp.Fetch, exp.With, exp.CTE, exp.Union, exp.Intersect, exp.Except, exp.Subquery, exp.Alias, exp.TableAlias, exp.Paren,
    exp.Star,
})
DROP_SECTIONS = ("extends", "map", "except")


class Blocked(ValueError):
    """A part of the extension whose SQL is not allowed in a document read untrusted."""


def _stub(text: str, tables: bool = False) -> str:
    """Every placeholder of the text as a plain column (`__maratus_ph_<name>`, or `__maratus_table_<name>` for a control's
    tables), outside quoted text as the model's own tokenizer finds them."""
    try:
        found = placeholders(text)
    except FormulaError as e:
        raise Blocked(str(e)) from e
    pieces, last = [], 0
    for start, end, name in found:
        prefix = "__maratus_table_" if tables else "__maratus_ph_"
        pieces += [text[last:start], f"{prefix}{name}"]
        last = end + 1
    return "".join([*pieces, text[last:]])


def _restore(text: str) -> str:
    out = PH.sub(r"{\1}", text)
    return TABLE_PH.sub(r"{\1}", out)


def canonical_sql(text: str) -> str:
    """An SQL expression over columns and placeholders, checked against ALLOWED; its text written by sqlglot."""
    try:
        tree = parse(_stub(text), DUCKDB)
        checked(tree)
    except ExpressionError as e:
        raise Blocked(str(e)) from e
    return _restore(tree.sql(dialect="duckdb"))


def _formula_names(text: str) -> frozenset[str]:
    return frozenset(WORDS.findall(text))


def canonical_formula(text: str) -> str:
    """A formula over measures (a derived measure, a guard, `min_group`), checked against ALLOWED; its text written by
    sqlglot with each measure reference as it was written."""
    stub = _stub(text)
    try:
        f = parse_formula(stub, _formula_names(stub))
        tree = checked(f.tree)
    except (FormulaError, ExpressionError) as e:
        raise Blocked(str(e)) from e
    out = tree.sql(dialect="duckdb")

    def put(m: re.Match[str]) -> str:
        j = int(m.group(1))
        if j >= len(f.refs):
            return m.group(0)
        r = f.refs[j]
        return r.name + "".join("@" + mod for mod in r.mods)
    return _restore(REF.sub(put, out))


def _not_allowed_query(node: exp.Expr, ctes: frozenset[str] = frozenset()) -> str:
    kind = type(node)
    if isinstance(node, exp.Table):
        name = node.name or ""
        if not node.db and not node.catalog and (name.startswith("__maratus_table_") or name.lower() in ctes):
            return ""
        return "a table not named by a {table} placeholder"
    if isinstance(node, exp.Column) and (not isinstance(node.this, exp.Identifier) or node.args.get("db") or node.args.get("catalog")):
        return "a column of another schema or all columns"
    if kind in QUERY_NODES:
        return ""
    if kind is exp.Anonymous:
        return "" if node.name.upper() in ALLOWED_CALLS else f"the function {node.name.upper()}"
    if kind in ALLOWED:
        return ""
    return f"the function {node.sql_name()}" if isinstance(node, exp.Func) else _named(kind)


def canonical_query(text: str) -> str:
    """A control's whole SELECT, checked against the same list of functions and constructs with its `{table}`
    placeholders; no table outside a placeholder, no statement but one SELECT."""
    stub = _stub(text, tables=True)
    try:
        trees = sqlglot.parse(stub, read="duckdb")
    except (ParseError, TokenError) as e:
        raise Blocked(f"not valid SQL: {(str(e).splitlines() or [''])[0]}") from e
    if len(trees) != 1 or not isinstance(trees[0], exp.Query):
        raise Blocked("expected one SELECT statement")
    tree = trees[0]
    ctes = frozenset(str(cte.alias_or_name).lower() for cte in tree.find_all(exp.CTE))
    for node in tree.walk():
        why = _not_allowed_query(node, ctes)
        if why:
            raise Blocked(f"{why} is not allowed in a document read untrusted ({node.sql()[:80]})")
        node.comments = None
    return _restore(tree.sql(dialect="duckdb"))


def _field(entry: dict[str, Any], key: str, what: str, kind: str = "sql") -> None:
    value = entry.get(key)
    if isinstance(value, str):
        try:
            entry[key] = canonical_sql(value) if kind == "sql" else canonical_formula(value)
        except Blocked as e:
            raise Blocked(f"{key}: {e}") from e


def _mapping_fields(entry: dict[str, Any], key: str, what: str) -> None:
    value = entry.get(key)
    if isinstance(value, dict):
        for n, text in list(value.items()):
            if isinstance(text, str):
                try:
                    value[n] = canonical_sql(text)
                except Blocked as e:
                    raise Blocked(f"{key}.{n}: {e}") from e


def check_table(entry: dict[str, Any], what: str, notes: list[str]) -> bool:
    if "sql" in entry:          # whatever it says: a SELECT of its own is what a document read untrusted may never bring
        raise Blocked("sql: a table given by SQL is not read from a document read untrusted")
    if "source" in entry:
        try:
            entry["source"] = table_name(entry["source"], f"{what}: source")
        except ModelError as e:
            del entry["source"]
            notes.append(f"{e}; left out")
    _mapping_fields(entry, "columns", what)
    if isinstance(groups := entry.get("groups"), dict):
        _check_groups(groups, what)
    if isinstance(union := entry.get("union"), dict):
        _check_union(union, what)
    return True


def _check_union(union: dict[str, Any], what: str) -> None:
    """The SQL of a union: each part's columns and condition; a plain name is a column whatever word it is."""
    of = union.get("parts")
    for n, p in of.items() if isinstance(of, dict) else ():
        if not isinstance(p, dict):
            continue
        _field(p, "where", f"{what}.{n}")
        if isinstance(columns := p.get("columns"), dict):
            sql = {c: x for c, x in columns.items() if not WORDS.fullmatch(str(x))}
            _mapping_fields({"columns": sql}, "columns", f"{what}.{n}")
            columns.update(sql)


def _check_groups(groups: dict[str, Any], what: str) -> None:
    """The SQL of a table of groups: its rows' condition and order, its columns' values and conditions."""
    _field(groups, "where", what)
    order = groups.get("order")
    if isinstance(order, (str, list)):
        items = [order] if isinstance(order, str) else order
        groups["order"] = [_ordered(x) if isinstance(x, str) else x for x in items]
    columns = groups.get("columns")
    for n, c in columns.items() if isinstance(columns, dict) else ():
        for key in ("expr", "where") if isinstance(c, dict) else ():
            _field(c, key, f"{what}.{n}")


def _ordered(text: str) -> str:
    """A key of an order, checked as SQL, with its direction."""
    m = ORDER.fullmatch(text)
    if m is None:
        raise Blocked("order: expected SQL on a row, maybe followed by desc")
    try:
        return canonical_sql(m[1]) + (f" {m[2]}" if m[2] else "")
    except Blocked as e:
        raise Blocked(f"order: {e}") from e


def check_fact(entry: dict[str, Any], what: str, notes: list[str]) -> bool:
    check_table(entry, what, notes)
    for key in ("from", "to", "last_day", "latest_end", "watermark", "loaded_at"):
        _field(entry, key, what)
    for key in ("date", "time"):        # a plain name is a column whatever word it is, and stays as written
        if not WORDS.fullmatch(str(entry.get(key))):
            _field(entry, key, what)
    if isinstance(dates := entry.get("dates"), dict):
        sql = {n: x for n, x in dates.items() if not WORDS.fullmatch(str(x))}
        _mapping_fields({"dates": sql}, "dates", what)
        dates.update(sql)
    for key in ("previous", "next"):
        value = entry.get(key)
        if isinstance(value, dict):
            for n, given in list(value.items()):
                text: Any = given.get("expr") if isinstance(given, dict) else given
                if isinstance(text, str):
                    try:
                        safe = canonical_sql(text)
                    except Blocked as e:
                        raise Blocked(f"{key}.{n}: {e}") from e
                    value[n] = {**given, "expr": safe} if isinstance(given, dict) else safe
    for key in ("previous", "next", "row_number", "pairs"):
        for n, given in value.items() if isinstance(value := entry.get(key), dict) else ():
            for part in ("where", "expr") if isinstance(given, dict) else ():
                if isinstance(given.get(part), str):
                    try:
                        given[part] = canonical_sql(given[part])
                    except Blocked as e:
                        raise Blocked(f"{key}.{n}.{part}: {e}") from e
    for n, c in counters.items() if isinstance(counters := entry.get("counters"), dict) else ():
        if isinstance(c, dict) and isinstance(c.get("of"), str):
            try:
                c["of"] = canonical_sql(c["of"])
            except Blocked as e:
                raise Blocked(f"counters.{n}.of: {e}") from e
    _ties(entry)
    changes = entry.get("changes")
    if isinstance(changes, dict):
        if isinstance(changes.get("where"), str):
            try:
                changes["where"] = canonical_sql(changes["where"])
            except Blocked as e:
                raise Blocked(f"changes.where: {e}") from e
        value = changes.get("value")
        if isinstance(value, str):
            try:
                changes["value"] = canonical_sql(value)
            except Blocked as e:
                raise Blocked(f"changes.value: {e}") from e
        elif isinstance(value, dict):
            for n, text in list(value.items()):
                if isinstance(text, str):
                    try:
                        value[n] = canonical_sql(text)
                    except Blocked as e:
                        raise Blocked(f"changes.value.{n}: {e}") from e
    return True


def _ties(entry: dict[str, Any]) -> None:
    """`ties` of a fact, or of a first or last value: SQL or a list of them, each maybe followed by asc or desc."""
    ties = entry.get("ties")
    items = [ties] if isinstance(ties, str) else ties
    if not isinstance(items, list):
        return
    out: list[Any] = []
    for x in items:
        if (m := ORDER.fullmatch(x) if isinstance(x, str) else None) is None:
            out.append(x)
            continue
        try:
            out.append(canonical_sql(m[1]) + (f" {m[2].lower()}" if m[2] else ""))
        except Blocked as e:
            raise Blocked(f"ties: {e}") from e
    entry["ties"] = out[0] if isinstance(ties, str) else out


def check_dimension(entry: dict[str, Any], what: str, notes: list[str]) -> bool:
    if "measure" in entry:
        return True
    if isinstance(entry.get("facts"), dict):
        _mapping_fields(entry, "facts", what)
        return True
    if entry.get("fact") is not None and "take" in entry:
        _field(entry, "expr", what)
        _field(entry, "where", what)
        _ties(entry)
        return True
    if entry.get("fact") is not None:
        _field(entry, "expr", what)
        return True
    if "expr" in entry:
        _field(entry, "expr", what)
    return True


def check_measure(entry: dict[str, Any], what: str, _notes: list[str]) -> bool:
    if "of" in entry or "per" in entry:
        _field(entry, "guard", what, "formula")
        _field(entry, "expr", what, "formula")
        return True
    if "agg" in entry or "fact" in entry:
        _field(entry, "expr", what)
        _field(entry, "where", what)
        _field(entry, "guard", what, "formula")
        return True
    _field(entry, "expr", what, "formula")
    _field(entry, "guard", what, "formula")
    return True


def check_modifier(entry: dict[str, Any], what: str, _notes: list[str]) -> bool:
    if "where" in entry and isinstance(entry["where"], str):
        try:
            entry["where"] = canonical_sql(entry["where"])
        except Blocked as e:
            raise Blocked(f"where: {e}") from e
    return True


def check_funnel(entry: dict[str, Any], what: str, _notes: list[str]) -> bool:
    steps = entry.get("steps")
    if isinstance(steps, dict):
        for n, text in list(steps.items()):
            if isinstance(text, str):
                try:
                    steps[n] = canonical_sql(text)
                except Blocked as e:
                    raise Blocked(f"steps.{n}: {e}") from e
    exclude = entry.get("exclude")
    if isinstance(exclude, dict):
        for n, spec in list(exclude.items()):
            if isinstance(spec, str):
                try:
                    exclude[n] = canonical_sql(spec)
                except Blocked as e:
                    raise Blocked(f"exclude.{n}: {e}") from e
            elif isinstance(spec, dict) and isinstance(spec.get("where"), str):
                try:
                    spec["where"] = canonical_sql(spec["where"])
                except Blocked as e:
                    raise Blocked(f"exclude.{n}.where: {e}") from e
    return True


def check_experiment(entry: dict[str, Any], what: str, _notes: list[str]) -> bool:
    _field(entry, "where", what)
    _field(entry, "loaded_at", what)
    return True


def check_control(entry: dict[str, Any], what: str, _notes: list[str]) -> bool:
    value = entry.get("sql")
    if isinstance(value, str):
        try:
            entry["sql"] = canonical_query(value)
        except Blocked as e:
            raise Blocked(f"sql: {e}") from e
    return True


def _drop_notes(notes: list[str], kind: str, name: str, why: Blocked) -> None:
    notes.append(f"{kind} {name}: {why}; left out")

