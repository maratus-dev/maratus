"""The clauses of a SELECT the endpoint would read past: each is refused, since an answer without it is another number (a
sample asked for and everything counted, one row per country asked for and two given). And its LIMIT, OFFSET, FETCH."""
from __future__ import annotations

from sqlglot import exp

from .reading import Refused, whole

# What the translation reads of each node; `locks` (FOR UPDATE) changes no row. Any other argument given is refused.
READ: dict[type[exp.Expr], tuple[str, ...]] = {
    exp.Select: ("with_", "expressions", "hint", "distinct", "from_", "laterals", "joins", "where", "group", "having", "order", "limit", "offset", "locks",
                 "windows", "qualify"),
    exp.Subquery: ("this", "alias", "with_"),
    exp.Table: ("this", "alias", "db", "catalog", "only", "joins", "laterals"),
    exp.Group: ("expressions",),
    exp.Distinct: ("expressions",),
    exp.Between: ("this", "low", "high"),
    exp.Limit: ("this", "expression"),
    exp.Offset: ("this", "expression"),
    exp.Fetch: ("direction", "count", "limit_options"),
    exp.Ordered: ("this", "desc", "nulls_first"),
    exp.TimestampTrunc: ("this", "unit"),
    exp.DateTrunc: ("this", "unit"),
}
SAID: dict[tuple[type[exp.Expr], str], str] = {
    (exp.Distinct, "on"): "DISTINCT ON", (exp.Between, "symmetric"): "BETWEEN SYMMETRIC",
    (exp.TimestampTrunc, "zone"): "a time zone in date_trunc", (exp.DateTrunc, "zone"): "a time zone in date_trunc"}


def check(tree: exp.Expr) -> None:
    """Refuse the statement for a clause the translation does not read."""
    for n in tree.walk():
        if (known := READ.get(type(n))) is not None and (extra := next((k for k, v in n.args.items() if v and k not in known), None)):
            said = SAID.get((type(n), extra)) or ("TABLESAMPLE" if extra == "sample" else extra.rstrip("_").upper().replace("_", " "))
            raise Refused(f"{said} is not supported over the model's table")
        if isinstance(n, exp.TableAlias) and n.args.get("columns") and not isinstance(n.parent, exp.CTE):
            raise Refused(f"{n.name}(...): new names for the columns of a table are not supported: name each column in the SELECT (country AS c)")
        if isinstance(n, exp.Distinct) and isinstance(n.parent, (exp.Sum, exp.Avg, exp.Anonymous)):
            raise Refused(f"{n.parent.sql(dialect='postgres')}: DISTINCT inside this aggregate is not supported: the measure counts every row once", "42803")


def limit_of(sel: exp.Select) -> int | None:
    """The rows LIMIT n or FETCH FIRST n ROWS ONLY keeps; None: all of them."""
    lim = sel.args.get("limit")
    if lim is None:
        return None
    if isinstance(lim, exp.Fetch):
        options = lim.args.get("limit_options")
        if options is not None and (options.args.get("percent") or options.args.get("with_ties")):
            raise Refused("FETCH FIRST takes a number of ROWS ONLY here (no PERCENT, no WITH TIES)")
        return whole(lim.args["count"], "FETCH FIRST") if lim.args.get("count") is not None else 1
    x = lim.expression
    if isinstance(x, exp.Null) or (isinstance(x, exp.Var) and x.name.upper() == "ALL"):
        return None
    return whole(x, "LIMIT")


def offset_of(sel: exp.Select) -> int:
    return whole(sel.args["offset"].expression, "OFFSET") if sel.args.get("offset") else 0


__all__ = ["check", "limit_of", "offset_of"]
