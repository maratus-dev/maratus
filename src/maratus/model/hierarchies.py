"""Hierarchies of a model: `managers: {table: employees, key: employee_id, hierarchy: {parent: manager_id}}`, a role of a
table that is every node above a row's node, itself included. What it reads is checked here, at load; its rows are
written by hierarchy.py, and what the data breaks (a cycle, a node with two parents) is counted by the profile
(hierarchy_checks.py)."""
from __future__ import annotations

from typing import Any

from .keys import MODEL_KEYS, _ident, _mapping
from .objects import DEPTH, DISTANCE, IS_LEAF, Dimension, Hierarchy, ModelError
from .tables import PATH

MAX_LEVELS = 1000           # as deep as ClickHouse recurses unless its settings say otherwise (max_recursive_cte_evaluation_depth)
OF_PAIRS = ("node", "ancestor", "distance")


def hierarchy_of(name: str, v: dict[str, Any]) -> Hierarchy:
    """The hierarchy of the role `name` from its entry in `tables`."""
    what = f"table {name}: hierarchy"
    spec = _mapping(v["hierarchy"], what, MODEL_KEYS["table hierarchy"])
    if v.get("bridge") is not None:
        raise ModelError(f"table {name}: `hierarchy` or `bridge`, not both: a hierarchy is a bridge the engine makes from its pairs")
    if v.get("table") is None or v["table"] == name:
        raise ModelError(f"{what}: it is a role of the table that holds the nodes, beside it, since a row reaches its own node by the one and "
                         f"every node above it by the other: name the role and give `table` (managers: {{table: {name}, key: ..., hierarchy: ...}})")
    if v.get("key") is None:
        raise ModelError(f"{what}: give `key`, the column of {v['table']} that names a node (employee_id)")
    parent, closure = spec.get("parent"), spec.get("closure")
    if (parent is None) == (closure is None):
        raise ModelError(f"{what}: give `parent`, the column of {v['table']} with the key of the node above (manager_id), or `closure`, "
                         "a table of pairs with its columns `node` and `ancestor`" + (", not both" if parent is not None else ""))
    table, key = _ident(v["table"], f"table {name}: table"), _ident(v["key"], f"table {name}: key")
    if parent is not None:
        if given := [k for k in OF_PAIRS if spec.get(k) is not None]:
            raise ModelError(f"{what}: {', '.join(given)} names a column of a closure table; with `parent` there is none")
        if parent == key:
            raise ModelError(f"{what}: parent is the key {key} itself; name the column with the key of the node above (manager_id)")
        return Hierarchy(table, key, parent=_ident(parent, f"{what}: parent"), max_levels=_levels(what, spec.get("max_levels", 100)))
    if spec.get("max_levels") is not None:
        raise ModelError(f"{what}: max_levels stops the way up a parent column; a closure table holds its pairs as they are: leave it out")
    if missing := [k for k in ("node", "ancestor") if spec.get(k) is None]:
        raise ModelError(f"{what}: closure needs `{'` and `'.join(missing)}`: the columns of {closure} that hold a node and a node above it")
    cols = {k: _ident(spec[k], f"{what}: {k}") for k in OF_PAIRS if spec.get(k) is not None}
    if len(set(cols.values())) < len(cols):
        raise ModelError(f"{what}: {', '.join(cols)} are {len(cols)} columns of {closure}, got {', '.join(cols.values())}")
    return Hierarchy(table, key, closure=_ident(closure, f"{what}: closure"), node=cols["node"], ancestor=cols["ancestor"], distance=cols.get("distance"))


def _levels(what: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 2 <= value <= MAX_LEVELS:
        raise ModelError(f"{what}: max_levels is the deepest level the tree may have, a whole number from 2 to {MAX_LEVELS} (100 when absent), got {value!r}")
    return value


def check_hierarchies(found: dict[str, Hierarchy], sources: dict[str, str], tables: dict[str, str | None]) -> None:
    """The tables the hierarchies read, each a table of the database, added to the model's."""
    for name, h in found.items():
        if h.closure is not None and (h.closure in sources or h.closure == h.table):
            raise ModelError(f"table {name}: hierarchy: closure {h.closure} is "
                             + ("the table of the nodes" if h.closure == h.table else f"a role of {sources[h.closure]}")
                             + "; name the database's table of pairs (node, ancestor)")
        for t in (h.table, h.closure):
            if t is not None:
                tables.setdefault(t, None)


def hierarchy_dimensions(found: dict[str, Hierarchy], dimensions: dict[str, Dimension]) -> dict[str, Dimension]:
    """The dimensions every hierarchy has: `managers__depth`, `managers__distance`, `managers__is_leaf`."""
    out: dict[str, Dimension] = {}
    for role, h in found.items():
        for col, description in ((DEPTH, f"Level in {role} (1: the top)"), (DISTANCE, f"Steps up to {role} (0: itself)"), (IS_LEAF, f"No one under it in {role} (1: a leaf)")):
            name, short = role + col, col.removeprefix(PATH)
            if name in dimensions:
                raise ModelError(f"dimension {name}: the name is the hierarchy {role}'s own (its {short}); choose another")
            if short in dimensions and dimensions[short].table in (h.table, role):
                raise ModelError(f"dimension {short}: read through the hierarchy {role} it would be {name}, the hierarchy's own {short}; "
                                 "give the dimension another name")
            out[name] = Dimension(name, role, col, description, values=(0, 1) if col == IS_LEAF else ())
    return out
