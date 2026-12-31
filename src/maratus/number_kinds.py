"""How the columns a state adds up hold their numbers, by the data profile's types: exactly (whole numbers, decimals) or as doubles.

A state read on one day is a running total of its rows' starts less their ends (builder/state_running.py). That is exact for exact numbers alone, so the
statement asks which they are; a column nobody told of (no connection, a file the catalog does not list) is added up in a way that is right for any
(builder/state_floats.py)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace

from sqlglot import exp

from . import sqltree as t
from .data_types import bare, family
from .join_types import width_of
from .model import Model, ModelError, Number


def with_numbers(model: Model, types: Iterable[tuple[str, str, str]], dialect: str) -> Model:
    """The model with the kinds of the numbers its states add up on a day (`types`: (table, column, type) by the catalog); itself where it has none."""
    tables = {m.facts[x.fact].table for m in (model, *model.entities.values()) for x in m.measures.values()
              if x.fact in m.facts and x.agg == "sum" and x.on in ("closing", "opening")}
    found: dict[str, dict[str, Number]] = {}
    for table, column, ty in types:
        if table in tables and family(ty) == "number":
            found.setdefault(table, {})[column.lower()] = "exact" if width_of(bare(ty), dialect) == "exact" else "double"
    if not found:
        return model

    def told(m: Model) -> Model:
        return replace(m, numbers=found, entities={n: told(x) for n, x in m.entities.items()}, trials={n: told(x) for n, x in m.trials.items()},
                       unzoned=None if m.unzoned is None else replace(m.unzoned, numbers=found),
                       unbound=None if m.unbound is None else replace(m.unbound, numbers=found))
    return told(model)


def number_of(expr: str, columns: Mapping[str, Number], table: str) -> Number | None:
    """How the value of an SQL expression over a table's columns is held; None where that is not plain from its columns: only sums, differences and
    products of columns and whole numbers are read (a division, a function and a number with places have another type on every database)."""
    if not columns or "{" in expr:
        return None
    try:
        tree = t.tree_of(expr)
    except ModelError:
        return None
    kinds: set[Number] = set()
    for node in tree.walk():
        match node:
            case exp.Column() if node.table in ("", table) and (kind := columns.get(node.name.lower())) is not None:
                kinds.add(kind)
            case exp.Literal() if not node.is_string and node.name.isdigit():
                pass
            case exp.Paren() | exp.Neg() | exp.Add() | exp.Sub() | exp.Mul() | exp.Identifier():
                pass
            case _:
                return None
    return None if not kinds else "double" if "double" in kinds else "exact"
