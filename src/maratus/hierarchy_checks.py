"""What the data can break in a hierarchy (hierarchy.py), counted once by the data profile (data_profile.py) and by
`engine.check()`, and said by every answer that reads one: a circle (a manager under their own subordinate), a way up
longer than `max_levels`, a node in several rows (two parents), a parent that is in no row; of a closure table, a node that
is not its own ancestor, two ways up or a pair missing on the only one, an end of a pair that is no node."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Literal, get_args

from sqlglot import exp

from . import sqltree as t
from .dialect import DuckDB
from .hierarchy import ANCESTOR, ROOTED, column, of, pairs_sql
from .model import Model
from .model.objects import DEPTH, DISTANCE, NODE, Hierarchy
from .notes import Note

if TYPE_CHECKING:
    from .builder import _Builder
    from .resolve import Inst

Fault = Literal["circle", "deep", "several", "missing", "alone"]
FAULTS: tuple[Fault, ...] = get_args(Fault)
Faults = tuple[tuple[str, Fault, int], ...]         # (the hierarchy, what is wrong, how many nodes), a row per fault looked for, 0 when none


def looked_for(h: Hierarchy) -> tuple[Fault, ...]:
    return ("circle", "deep", "several", "missing") if h.closure is None else ("circle", "several", "missing", "alone")


def faults_sql(h: Hierarchy, rel: Callable[[str], str], d: DuckDB) -> str:
    """Rows of (the fault's position in `looked_for`, the nodes that have it), one per fault: one statement."""
    counts = _of_closure(h, h.closure, rel) if h.closure is not None else _of_parent(h, rel, d)
    return t.duckdb_text(t.union_all(counts))


def _count(j: int, from_: t.Piece, where: t.Piece | None = None, joins: Sequence[exp.Join] = ()) -> exp.Select:
    return t.select([t.alias(t.lit(j), "j"), t.alias(t.agg("count"), "n")], from_, where, joins=joins)


def _of_parent(h: Hierarchy, rel: Callable[[str], str], d: DuckDB) -> list[exp.Expr]:
    """A way up that reaches no root has met `max_levels` nodes when it is long, fewer when it goes in a circle."""
    table, key, parent = rel(h.table), h.key, str(h.parent)

    def lost(long: bool) -> exp.Subquery:
        met = t.compare(t.agg("count"), ">=" if long else "<", t.lit(h.max_levels))
        return t.subquery(t.select([column(NODE, "p")], t.subquery(pairs_sql(h, rel, d), "p"), group_by=[column(NODE, "p")],
                                   having=t.and_(t.compare(t.agg("max", column(ROOTED, "p")), "=", t.lit(0)), met)), "g")
    rows = t.select([column(key, "e")], of(table, "e"), t.not_(t.is_null(column(key, "e"))), group_by=[column(key, "e")],
                    having=t.compare(t.agg("count"), ">", t.lit(1)))
    return [_count(0, lost(long=False)), _count(1, lost(long=True)), _count(2, t.subquery(rows, "g")),
            _count(3, of(table, "e"), t.and_(t.not_(t.is_null(column(parent, "e"))), t.is_null(column(key, "p"))),
                   [t.join(of(table, "p"), t.compare(column(key, "p"), "=", column(parent, "e")), "LEFT")])]


def _of_closure(h: Hierarchy, closure: str, rel: Callable[[str], str]) -> list[exp.Expr]:
    """The nodes above a node stand one per level when it has one way up and no pair is missing."""
    def pairs(as_: str) -> exp.Subquery:
        return t.subquery(pairs_sql(h, rel, DuckDB()), as_)

    def nodes(having: exp.Expr, where: exp.Expr | None = None) -> exp.Subquery:
        return t.subquery(t.select([column(NODE, "p")], pairs("p"), where, group_by=[column(NODE, "p")], having=having), "g")
    other = t.compare(column(ANCESTOR, "p"), "<>", column(NODE, "p"))
    circle = t.select([column(NODE, "p")], pairs("p"), other, distinct=True, joins=[t.join(pairs("q"), t.and_(
        t.compare(column(NODE, "q"), "=", column(ANCESTOR, "p")), t.compare(column(ANCESTOR, "q"), "=", column(NODE, "p"))))])
    line = t.or_(t.compare(t.agg("count", column(DEPTH, "p"), distinct=True), "<", t.agg("count")),
                 t.compare(t.agg("max", column(DEPTH, "p")), "<>", t.agg("count")))
    itself = t.agg("max", t.case([(other.copy(), t.lit(0))], t.lit(1)))
    ends = t.union([t.select([t.alias(column(c, "p"), "k", quoted=False)], pairs("p")) for c in (NODE, ANCESTOR)])
    return [_count(0, t.subquery(circle, "g")), _count(1, nodes(line, other.copy())),
            _count(2, t.subquery(ends, "k"), t.is_null(column(h.key, "e")),
                   [t.join(of(rel(h.table), "e"), t.compare(column(h.key, "e"), "=", column("k", "k")), "LEFT")]),
            _count(3, nodes(t.compare(itself, "=", t.lit(0))))]


def read_faults(h: Hierarchy, rows: Sequence[Sequence[Any]]) -> list[list[Any]]:
    """[fault, nodes] of each fault looked for, from the rows of `faults_sql`."""
    found = {int(j): int(n or 0) for j, n in rows}
    return [[f, found.get(j, 0)] for j, f in enumerate(looked_for(h))]


def said(role: str, h: Hierarchy, fault: Fault, n: int) -> str:
    """One fault in words: what the data has, what the answer does with it, how to repair it."""
    one = n == 1
    nodes = f"{n:,} {h.key} {'is' if one else 'are'}"
    match fault:
        case "circle":
            return (f"{nodes} in a circle or under one (a node above itself): the way up reaches no top, each such node is counted once under "
                    f"every node it meets, and {role}__depth is empty for {'it' if one else 'them'}" if h.closure is None else
                    f"{nodes} in a circle (above and under the same node): each is counted once under every node it is paired with, and the levels mean nothing there")
        case "deep":
            return (f"{nodes} deeper than {h.max_levels} levels: the nodes above that are not reached and do not count {'it' if one else 'them'}, "
                    f"and {role}__depth is empty; raise `max_levels` of the hierarchy")
        case "several":
            return (f"{nodes} in several rows of {h.table} (two parents, or versions of a row): what is under {'it' if one else 'them'} is counted "
                    f"once under each parent and all above it" if h.closure is None else
                    f"{nodes} not on one line of ancestors, one per level (two parents, or a pair missing in {h.closure}): counted under those {h.closure} names")
        case "missing":
            return (f"{n:,} {'row has' if one else 'rows have'} a {h.parent} that no row of {h.table} has: {'it is' if one else 'they are'} taken as "
                    f"{'a root' if one else 'roots'}, and nothing above counts {'it' if one else 'them'}" if h.closure is None else
                    f"{nodes} in {h.closure} and in no row of {h.table}: {'its' if one else 'their'} rows are under an empty name")
        case "alone":
            return (f"{nodes} not paired with {'itself' if one else 'themselves'} in {h.closure}: {'its' if one else 'their'} own rows are counted under the nodes above "
                    f"only, and not under {'it' if one else 'them'}; add the pair ({h.node} = {h.ancestor})")


def hierarchy_notes(model: Model, read: Sequence[str], faults: Faults | None, why: str, skipped: dict[str, str]) -> list[Note]:
    """HIERARCHY_BROKEN for each hierarchy an answer reads whose data is not a tree, HIERARCHY_NOT_CHECKED for those not
    looked at (`faults` None: no profile, `why`; `skipped`: hierarchy -> why the profile left it out)."""
    out: list[Note] = []
    unread: dict[str, str] = {}
    for role in read:
        if (h := model.hierarchies.get(role)) is None:
            continue
        found = [(f, n) for r, f, n in faults or () if r == role]
        if not found:
            unread[role] = why if faults is None else skipped.get(role, "not in the data profile")
        out += [Note("HIERARCHY_BROKEN", f"{role}: {said(role, h, f, n)} (by the data profile)") for f, n in found if n]
    if unread:
        out.append(Note("HIERARCHY_NOT_CHECKED", f"{', '.join(unread)}: whether the data is a tree was not checked ({'; '.join(dict.fromkeys(unread.values()))}): "
                        "a circle, a node with two parents or a parent that is in no row would change the numbers with no note; "
                        "engine.read_profile(con) looks, Engine(..., profile=...) takes it, engine.check() too"))
    return out


def counted_under(b: _Builder, i: Inst, role: str) -> list[Note]:
    """MANY_VALUES of an instance broken down by a hierarchy; none where a filter leaves each row one node of it: one
    distance (0: its own node, 1: the one above), or one level."""
    given = [*b.filters(i), *(x for f in i.filters for x in b.m.modifiers[f].filters)]
    if any(d in (role + DISTANCE, role + DEPTH) and a.one_of is not None and len(set(a.one_of)) == 1 for d, a in given):
        return []
    return [Note("MANY_VALUES", f"{role}: a row of the answer holds a node with everyone under it, so a row of the data is counted once under each node "
                f"above it: the rows add up to more than the total, which counts it once; a node's own rows: {role}{DISTANCE} = 0")]
