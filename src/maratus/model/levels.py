"""A level read now and then (a meter's total, a stock counted by hand, a balance written when it moves): a measure of a fact with rows on a
date may say `read: closing` or `opening`, as one of a fact of intervals does, and reads the last value KNOWN of each key. It is
loaded as what it means, a fact of changes over the readings that have a value (model/changes.py), one per such measure. The rules are
in SEMANTICS.md, section 10, the design in docs/design/counters.md."""
from __future__ import annotations

from typing import Any

from ..formula import dimensions_of
from ..renamed import value_now
from .objects import ModelError

LEVEL_READS = ("closing", "opening")
LEVEL = "level"                 # the column of the derived table that holds the reading
NOT_BESIDE = (("date", "a reading is known from the fact's own date on"), ("via", "a level has the dimensions of its key"))


def with_levels(raw: dict[str, Any]) -> dict[str, Any]:
    """The model as written, each measure that reads a level of a fact with rows on a date as one of a fact of changes."""
    facts, measures = raw.get("facts"), raw.get("measures")
    if not isinstance(facts, dict) or not isinstance(measures, dict):
        return raw                                          # said where they are loaded
    made: dict[str, dict[str, Any]] = {}
    changed: dict[str, dict[str, Any]] = {}
    for name, v in measures.items():
        f = facts.get(v["fact"]) if isinstance(v, dict) and isinstance(v.get("fact"), str) else None
        if not isinstance(v, dict) or v.get("read") is None or not isinstance(f, dict) or f.get("from") is not None or f.get("changes") is not None or f.get("to") is not None:
            continue
        if v["read"] not in LEVEL_READS:
            raise ModelError(f"measure {name}: read: {v['read']} is for a measure of a fact of intervals (one with `from`); {v['fact']} has rows on a date, of which a measure "
                             "reads the last value known: read: closing (at the end of the days) or opening (before them); its average over days is a measure of it: "
                             "{agg: avg, of: closing, per: day}" + value_now("base measure", "read", v["read"]))
        fact = known_of(str(name))
        if fact in facts or fact in (raw.get("tables") or {}):
            raise ModelError(f"measure {name}: read: {v['read']} derives the fact {fact} (the readings known), and the model has a fact or a table of that name; rename one")
        made[fact] = _known(str(name), v, f)
        changed[name] = {**{k: x for k, x in v.items() if k != "where"}, "fact": fact, "expr": LEVEL}
    return raw if not made else {**raw, "facts": {**facts, **made}, "measures": {n: changed.get(n, v) for n, v in measures.items()}}


def known_of(measure: str) -> str:
    return f"{measure}_known"


def _known(name: str, v: dict[str, Any], f: dict[str, Any]) -> dict[str, Any]:
    """The fact of changes of a measure's readings: per key, the value of `expr` on the rows that have one and pass `where`."""
    what, fact = f"measure {name}: read: {v['read']}", v["fact"]
    key, expr, where = f.get("previous_per") or f.get("entity"), v.get("expr"), v.get("where")
    if isinstance(key, list):
        if len(key) != 1:
            raise ModelError(f"{what} is the level each key has, and {fact} has several columns in previous_per; a level is told apart by one: read the measure on a fact with one (not built)")
        key = key[0]
    if key is None:
        raise ModelError(f"{what} is the level each key has, and {fact} has no `entity`; previous_per names the column that tells the levels apart "
                         "(previous_per: meter_id)")
    if f.get("date") is None:
        raise ModelError(f"{what}: {fact} has no `date`: which reading is the last is not known")
    if not isinstance(expr, str) or not expr.strip():
        raise ModelError(f"measure {name}: read is for a measure of a fact of intervals (one with `from`), or of a level: `expr` then names the column of {fact} that holds the reading")
    for k, why in NOT_BESIDE:
        if v.get(k) is not None:
            raise ModelError(f"{what}: `{k}` does not go with it ({why}); leave it out")
    for k, text in (("expr", expr), ("where", where)):
        if isinstance(text, str) and (read := dimensions_of(text)):
            raise ModelError(f"{what}: {k} reads {{{read[0]}}}; which readings there are is read on the columns of {fact} only: name the column, or filter the request")
    changes = {"of": fact, "key": key, "value": {LEVEL: expr}, "where": " AND ".join([f"({expr}) IS NOT NULL", *([f"({where})"] if where is not None else [])])}
    if f.get("ties") is None:
        changes["pick"] = "max"                             # as a last value of several at one moment (SEMANTICS section 1)
    joins = {t: c for t, c in f["joins"].items() if c == key} if isinstance(f.get("joins"), dict) else {}
    return {"changes": changes, **({"joins": joins} if joins else {})}
