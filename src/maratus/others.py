"""The row `is_other` over everything `limit` leaves out (`others: true` in a request; docs/design/others.md).

    {"measures": ["revenue", "aov"], "by": ["month", "country"], "sort": ["revenue", "desc"], "limit": 5, "others": true}

The groups kept are the first `limit` rows of the request without its keys of time (Query.kept): a statement of its own, the CTEs `ranked` (every
group numbered) and `kept` (the first ones). The rows of every other group go to the row is_other of their other keys, where the measures are counted
again, by the merge of the model's small groups (min_group; statement_parts._merged)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from . import sqltree as t
from .builder.lookups import _adds
from .calc_words import _calc
from .dialect import DuckDB
from .errors import Conflict, QueryError
from .labels import is_label
from .model import Model
from .notes import Note
from .request import OTHER, Key, Query, RollupUse, is_flag
from .resolve import Resolver
from .shown import merged_shown
from .statement_ctes import SharedRows
from .statement_types import Merged
from .totals import MERGED_KINDS, _merged_keys, _merges
from .warned import Counting, LimitTied, names

if TYPE_CHECKING:
    from .statement_parts import Parts

KEPT, RANKED = "kept", "ranked"          # the CTEs of the groups kept (Merged.cte), and of every group in the order that chooses them
REFUSED = {
    "having": "it drops rows of the breakdown, and whether the row of the others counts them would be a guess: filter on a dimension, or ask for one of "
              "the two",
    "subtotals": "each level of subtotal rows would have others of its own: ask for it apart",
    "candidates": "only the candidates are counted there, and the row of the others needs every group",
}


def parse_others(body: Mapping[str, Any], limit: int | None, keys: Sequence[Key]) -> bool:
    """`others` checked against the rest of the request."""
    spec = body.get("others", False)
    if not isinstance(spec, bool):
        raise QueryError("others: expected true or false (true: one more row over everything `limit` leaves out)")
    if not spec:
        return False
    if limit is None:
        raise Conflict("others: the row over everything `limit` leaves out: give `limit`, and `sort` for which groups come first")
    for key, why in REFUSED.items():
        if body.get(key):
            raise Conflict(f"others, {key}: {why}")
    if isinstance(body.get("fill"), list):
        raise Conflict("fill, others: an answer with the row of the others is not filled, so a declared value without rows would be missing among the groups "
                       "kept: leave the list out of `fill`, or ask without `others`")
    if not any(k.kind in MERGED_KINDS for k in keys):
        raise Conflict("others: merges values of dimensions, and `by` has none: a period, a step of life or an axis key is never merged")
    return True


def keeping(model: Model, q: Query) -> Query:
    """The request with `others` as its statement reads it: `limit` chooses the groups (Query.kept) and cuts no row."""
    if not q.others:
        return q
    if _merges(model, q):
        raise Conflict("others: the model merges the small groups of this breakdown into the same row (min_group): \"min_group\": false leaves the "
                       "row to `others`")
    merged = tuple(q.by[j] for j in _merged_keys(model, q))
    sort = tuple((c, way) for c, way in q.sort or () if c in merged or c in q.measures)
    timed = len(merged) < len(q.by)
    if timed:
        r = Resolver(model, q.guards, q.period)
        for c in (c for c, _ in sort if c in q.measures):
            if any((x := _calc(n)) is not None and x.kind != "complete" for n in r.ref(c).walk()):
                raise Conflict(f"others: the groups are chosen over the whole request, without {', '.join(k for k in q.by if k not in merged)}, and {c} is "
                               f"calculated over the rows of the answer: `sort` by another measure")
    kept = replace(q, by=merged, sort=sort or None, totals=False, others=False, fill=False, intervals=None, bootstrap=None, log_scale=False, ranges=False,
                   merging="the groups `others` keeps" if timed else "")
    return replace(q, limit=None, kept=kept)


def merged_groups(model: Model, q: Query) -> Merged:
    """The merge of an answer, or of an inner statement of it (Query.other): its keys told apart, its keys emptied."""
    if q.of_shown:
        return merged_shown(q)
    told_by = q.other[0] if q.other is not None else len(q.by)
    keys = _merged_keys(model, replace(q, by=q.by[:told_by]))
    return Merged(told_by, list(q.other[1]) if q.other is not None else keys, keys if q.kept is not None else list(range(told_by)), q.kept is not None)


def kept_groups(model: Model, kept: Query, told: Sequence[int], tables: dict[str, str], dialect: DuckDB, built: dict[str, dt.date | None] | None = None,
                used: list[RollupUse] | None = None, shared: SharedRows | None = None) -> list[exp.CTE]:
    """The CTEs `ranked` and `kept` (its columns k<j> at the positions `told` of the answer's `by`). A sum that orders the groups is rounded as a
    dimension from a measure is: `kept` is read by each part, computed again on Trino and ClickHouse, and must hold the same groups in all of them."""
    from .statement import _statement  # the statement these are parts of: imported when used
    assert kept.limit is not None
    mine: list[RollupUse] = []
    asked = replace(kept, sort=None, limit=None, sampling=replace(kept.sampling, ctes=()))
    rows, _, _ = _statement(model, asked, tables, dialect, whole=kept.merging or "", built=built, used=mine, shared=shared)
    if used is not None:
        used.extend(replace(u, rows="the groups `others` keeps") for u in mine)

    def by_sort() -> list[exp.Ordered]:
        return [t.ordered(_shown(model, kept, c, dialect), way == "desc") for c, way in kept.sort or ()]
    order = [*by_sort(), *(t.ordered(t.col(n, "s")) for n in kept.by if n not in dict(kept.sort or ()))]
    columns = [*(t.alias(t.col(n, "s"), f"k{j}", quoted=False) for j, n in zip(told, kept.by, strict=True)),
               t.alias(t.window(t.func("row_number"), order=order), "__n", quoted=False)]
    if _values(kept):
        valued = t.or_(*(t.not_(t.is_null(t.col(c, "s"))) for c in _values(kept)))
        columns += [t.alias(t.case([(valued, t.window(t.func("rank"), order=by_sort()))]), "__k", quoted=False),
                    t.alias(t.window(t.agg("count"), partition=[_shown(model, kept, c, dialect) for c, _ in kept.sort or ()]), "__t", quoted=False)]
    first = t.compare(t.col("__n", "s", quoted=False), "<=", t.lit(kept.limit))
    keys = [t.alias(t.col(f"k{j}", "s", quoted=False), f"k{j}", quoted=False) for j in told]
    return [t.cte(RANKED, t.select(columns, t.subquery(rows, "s"))),
            t.cte(KEPT, t.select([*keys, t.alias(t.lit(1), "__small", quoted=False)], t.table(RANKED, "s"), where=first))]


def _values(kept: Query) -> list[str]:
    """The measures that order the groups."""
    return [c for c, _ in kept.sort or () if c in kept.measures]


def _shown(model: Model, kept: Query, c: str, dialect: DuckDB) -> exp.Expr:
    """A column of `sort` as the groups are ordered by it: a sum rounded, a key, a word (a CASE of labels) or a flag (a comparison) as it is."""
    name = c.split("@")[0]
    summed = c in kept.measures and _adds(model, c) and not is_label(model, name) and not is_flag(model, name)
    return dialect.steady_t(t.col(c, "s")) if summed else t.col(c, "s")


def tied_at_cut(parts: Parts) -> None:
    """TIED_AT_CUT for the groups equal in the measures of `sort` on both sides of the cut, counted over `ranked` for the statement `run` sends."""
    q, hoisted = parts.q, parts.hoisted
    if q.kept is None or q.kept.limit is None or hoisted is None or not parts.b.d.counts_orphans or not _values(q.kept):
        return
    sort = tuple(c for c, _ in q.kept.sort or ())
    rest = tuple(k for k in q.kept.by if k not in sort)
    if not rest:
        return
    what = LimitTied(q.kept.limit, sort, tuple(_values(q.kept)), rest)
    last = [t.agg("max", t.case([(t.compare(t.col("__n", quoted=False), "=", t.lit(q.kept.limit)), t.col(c, quoted=False))])) for c in ("__k", "__t")]
    named = [t.alias(x, n) for x, n in zip(last, names(len(hoisted.warned), what), strict=True)]
    hoisted.warned.append(Counting(t.select(named, t.table(RANKED)), what))


def others_note(q: Query, kept: Query, over_rows: bool) -> Note:
    """OTHERS: which groups the answer keeps, and what the row of the others is. `over_rows`: a formula is calculated over the rows of the answer."""
    stay = [k for k in q.by if k not in kept.by]
    first = ", ".join(f"{c} {way}" for c, way in kept.sort or ()) or ", ".join(kept.by)
    text = f"every {' x '.join(kept.by)} after the first {kept.limit} by {first} is merged into one row, {OTHER}"
    if stay:
        text += (f", one per value of {', '.join(stay)}; which ones come first is told over the whole request, not in each {stay[0]}, and a "
                 f"{stay[0]} without rows of a group is not added")
    text += "; its measures are counted again over those rows, not added up"
    if over_rows:
        text += "; a calculation over the rows of the answer (a rank) sees the groups kept, and is empty in that row"
    return Note("OTHERS", text)
