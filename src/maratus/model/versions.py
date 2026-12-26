"""A fact that holds several publications of the same period (`versions`): a budget adopted and modified, a statement
restated, forecasts of one month made in different months (docs/design/versions.md). What the key says and what it refuses."""
from __future__ import annotations

from typing import Any

from ..formula import FormulaError, dimensions_of, qualify
from .facts import Fact, Versions
from .keys import MODEL_KEYS, _ident, _mapping
from .objects import Model, ModelError
from .refs import IDENT
from .tables import _own_table
from .total_rows import tells

# keys of a fact that read its rows another way than one by one, and why each is not built with `versions`
NOT_VERSIONED = (("from", "the rows of a fact of intervals already follow each other"), ("changes", "a fact of changes is a fact of intervals"),
                 ("previous", "the previous row may be another version of the same record"),
                 ("next", "the next row may be another version of the same record"),
                 ("row_number", "a row's number would count the versions of one record"),
                 ("pairs", "a row would make pairs with other versions of the same record"),
                 ("counters", "the reading before would be another version of the same one"))


def versions_of(name: str, v: dict[str, Any]) -> Versions | None:
    """`versions: {version, per, lines, values, default}` of a fact; None without it."""
    if v.get("versions") is None:
        return None
    what = f"fact {name}: versions"
    raw = _mapping(v["versions"], what, MODEL_KEYS["fact versions"])
    if raw.get("version") is None or raw.get("per") is None:
        raise ModelError(f"{what}: `version` names the column that tells the publications apart, `per` the columns of one record "
                         "(versions: {version: published_on, per: [month, account]})")
    table = str(v.get("table") or name)
    told, per = (_values(raw.get(k), table, f"{what}: {k}") for k in ("version", "per"))
    lines = _columns(raw.get("lines"), f"{what}: lines")
    if not told or not per:
        raise ModelError(f"{what}: `version` and `per` name a column or a list of them ({{version: published_on, per: [month, account]}})")
    if both := next((c for c in told if c in per), None):
        raise ModelError(f"{what}: per: {both} tells the versions of a record apart, so it is no part of the record: leave it out of `per`")
    if both := next((c for c in lines if c in (*told, *per)), None):
        raise ModelError(f"{what}: lines: {both} is in `{'version' if both in told else 'per'}` already: `lines` names what tells the rows of one version of a "
                         "record apart")
    for key, column in [("date", v.get("date")), *((f"dates: {d}", c) for d, c in (v["dates"].items() if isinstance(v.get("dates"), dict) else ()))]:
        if column in told:
            raise ModelError(f"{what}: version: {column} is the fact's `{key}` too, so a period would cut the versions instead of what they are about: date the "
                             f"rows by the period they speak of (the month of the statement, the first day of the budget's year)")
    for key, why in NOT_VERSIONED:
        if v.get(key) not in (None, False):
            raise ModelError(f"{what}: not built with `{key}` ({why}); drop one of them")
    default = raw.get("default", "last")
    if default not in ("last", "first"):
        raise ModelError(f"{what}: default: last (the latest version of each record, when a request names none) or first, not {default!r}")
    values = _listed(raw.get("values"), what)
    if values and len(told) > 1:
        raise ModelError(f"{what}: values: it names the versions of one column, and `version` has {len(told)}: they are compared column by column, each by its values")
    return Versions(told, per, lines, values, "first" if default == "first" else "last")


def _values(raw: Any, table: str, what: str) -> tuple[str, ...]:
    """A column of the fact's table or SQL over them (`CAST(uploaded_at AS DATE)`), or a list of these, each once; none when absent."""
    given = raw if isinstance(raw, list) else [] if raw is None else [raw]
    out = tuple(x if isinstance(x, str) and x.strip() and not IDENT.fullmatch(x) else _ident(x, what) for x in given)
    for x in out:
        _own(x, table, what)
    if len(set(out)) != len(out):
        raise ModelError(f"{what}: named twice")
    return out


def _own(sql: str, table: str, what: str) -> None:
    """Refuse SQL that reads more than the columns of the fact's table: a version is chosen on the rows of the fact alone."""
    if read := dimensions_of(sql):
        raise ModelError(f"{what}: reads {{{read[0]}}}; it reads the columns of {table} only")
    try:
        qualify(sql, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    _own_table(sql, table, what, "put the column on the fact's table upstream")


def _columns(raw: Any, what: str) -> tuple[str, ...]:
    """A column or a list of them, each once; none when absent."""
    out = tuple(_ident(c, what) for c in (raw if isinstance(raw, list) else [] if raw is None else [raw]))
    if len(set(out)) != len(out):
        raise ModelError(f"{what}: a column is named twice")
    return out


def _listed(raw: Any, what: str) -> tuple[str | int | float, ...]:
    """`values: [adopted, modified]`: the versions from the first to the last, for names that do not sort so."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw or not all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in raw) or len(set(raw)) != len(raw):
        raise ModelError(f"{what}: values: the names of the versions from the first to the last, each once ([adopted, modified]); dates and numbers "
                         "need none")
    return tuple(raw)


def tells_versions(model: Model, f: Fact, d: str) -> bool:
    """Whether the dimension's value on a row of the fact is that of the row's version: its expression reads a column that
    tells the versions apart, or it is reached by a join on one. A breakdown by it does not split the fact's sums."""
    return f.versions is not None and tells(model, f, d, f.versions.telling)


def check_versions(model: Model) -> None:
    """Refuse what reads the rows of a fact with `versions` without choosing among them."""
    for f in model.facts.values():
        if f.versions is None or f.of is not None:
            continue
        what = f"{f.name} holds several versions of a record (`versions`)"
        if model.entity is not None and model.source(f.table) == model.source(model.entity.table):
            raise ModelError(f"fact {f.name}: versions: its table is the entity's, which has one row per entity: give the versions a table of their own")
        if fn := next((x.name for x in model.funnels.values() if x.fact == f.name), None):
            raise ModelError(f"funnel {fn}: {what}, and a funnel over them is not built: its steps would be met once per version")
        if d := next((x.name for x in model.dimensions.values() if x.take_fact == f.name), None):
            raise ModelError(f"dimension {d}: {what}, and a first or last value over them is not built; read it with a measure (max, min)")
        if d := next((x.name for x in model.dimensions.values() if x.measure and x.per and tells_versions(model, f, x.per)), None):
            raise ModelError(f"dimension {d}: {what}, and a value counted per {model.dimensions[d].per} (`per`) would be counted per version: not "
                             "built; a measure by that dimension reads each version")
        if r := next((x.name for x in model.rollups.values() if x.fact == f.name), None):
            raise ModelError(f"rollup {r}: {what}, and a rollup of them is not built: read {f.name} from its rows (drop the rollup)")
