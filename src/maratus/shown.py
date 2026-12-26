"""The totals row of the rows shown (`totals: shown` in a request; docs/design/totals_shown.md).

    {"measures": ["revenue", "buyers"], "by": ["country"], "sort": ["revenue", "desc"], "limit": 5, "totals": "shown"}

The answer without its totals row is the CTE `shown`, read twice: for its rows, and for their keys. The totals row is a statement by the same keys
(Query.of_shown) that keeps the facts' rows of those keys and merges them into one row, by the merge of the model's small groups (min_group) and of
`others` (statement_parts._merged). A trim ranks there as in the totals row of the whole answer: over every row, shown or not (builder/trims.ranking)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from . import sqltree as t
from .errors import Conflict, QueryError
from .model import Model
from .notes import Note
from .request import TOTAL, Key, Query
from .resolve import Inst, _show
from .statement_types import Merged, Part
from .totals import MERGED_KINDS, _merges

if TYPE_CHECKING:
    from .builder import _Builder
    from .statement_parts import Parts

SHOWN = "shown"                      # the word of `totals`, and the CTE of the rows shown
WHOLE_TOTAL = '`"totals": true` counts every row'


def parse_totals(body: Mapping[str, Any], by: Sequence[str]) -> tuple[bool, bool]:
    """`totals` of a request: (whether the answer has the row, whether it counts the rows shown alone). With `others` every row is shown, and so is it
    where nothing cuts the rows: the totals row is that of the whole answer."""
    spec = body.get("totals", False)
    if not isinstance(spec, bool) and spec != SHOWN:
        raise QueryError(f'totals: expected true, false or "{SHOWN}" (the row {TOTAL} over the rows `having` and `limit` keep)')
    if spec and not by:
        raise Conflict("totals: a request without `by` is its own total")
    return bool(spec), spec == SHOWN and bool(body.get("limit") is not None or body.get("having")) and not body.get("others")


def check_shown(body: Mapping[str, Any], keys: Sequence[Key]) -> None:
    """Refuses what the totals row of the rows shown is not built with."""
    if body.get("subtotals"):
        raise Conflict(f'totals: "{SHOWN}", subtotals: the subtotal rows count every row of their group, and the totals row would not: ask for it apart')
    if body.get("intervals"):
        raise Conflict(f'totals: "{SHOWN}", intervals: the row over the rows shown has no interval yet: {WHOLE_TOTAL}, with its interval')
    if lived := [k.name for k in keys if k.kind in ("cohort", "life", "axis")]:
        raise Conflict(f'totals: "{SHOWN}", by {lived[0]}: a cohort or a step not lived through yet has no value in its row, and a row over them would count the '
                       f"part of it lived so far: {WHOLE_TOTAL}")


def refuse_shown(model: Model, q: Query, over_levels: bool) -> None:
    """Refuses it where the model merges small groups, and beside a rank among the rows of every level (ranked before `limit` cuts the rows)."""
    if _merges(model, q):
        raise Conflict(f'totals: "{SHOWN}": the model merges the small groups of this breakdown into one row (min_group): "min_group": false shows them as they are')
    if over_levels:
        raise Conflict(f'totals: "{SHOWN}": a rank over all_levels ranks the totals row before `limit` cuts the rows it is over: {WHOLE_TOTAL}')


def refuse_levels(b: _Builder, insts: Sequence[Inst], emptied: Sequence[int]) -> None:
    """Refuses a level read on a day of each period (a state, a stock): over several periods it would be added up over time."""
    for i in insts:
        timed = [b.by[j].name for j in b.kept(i) if j in emptied and b.by[j].kind not in MERGED_KINDS]
        if timed and (b.state(i) or b.m.measures[i.measure].kind == "stock"):
            raise Conflict(f'totals: "{SHOWN}": {_show(i)} is a level read in each {timed[0]}, and the {timed[0]}s shown would add it up over time: {WHOLE_TOTAL}, read as '
                           f"without {timed[0]}")


def merged_shown(q: Query) -> Merged:
    """The merge of the totals row: every key of the answer emptied (of an inner statement of it: Query.other says which)."""
    told_by = q.other[0] if q.other is not None else len(q.by)
    return Merged(told_by, list(q.other[1]) if q.other is not None else list(range(told_by)), list(range(told_by)), keeps=True, alone=True)


def shown_keys(q: Query, told_by: int) -> exp.CTE:
    """The CTE `kept` of the keys of the rows shown."""
    return t.cte("kept", t.select([*(t.alias(t.col(n, "s"), f"k{j}", quoted=False) for j, n in enumerate(q.by[:told_by])),
                                   t.alias(t.lit(1), "__small", quoted=False)], t.table(SHOWN, "s")))


def one_row(parts: Parts) -> None:
    """A part with the one row of the totals and no measure: the row is there when no row is shown (its counts and sums 0)."""
    from .statement_ctes import _empty_key, never  # its module imports the builder, which imports the request: imported when used
    p, b = parts.name(), parts.b
    # empty, of the key's type: a dimension over dimensions (coalesce({plan}, 'none')) has a value over empty ones
    keys = [t.alias(t.case([(never(), _empty_key(parts.model, b, k))]), f"k{j}", quoted=False) for j, k in enumerate(b.by)]
    parts.ctes.append(t.cte(p, t.select([*keys, t.alias(t.lit(1), "ko", quoted=False), t.alias(t.lit(1), "__h", quoted=False)])))
    parts.parts.append(Part(p, []))


def shown_note(q: Query) -> Note:
    """TOTALS_SHOWN: which rows the totals row counts."""
    cut = " and ".join(f"`{k}`" for k, there in (("having", q.having), ("limit", q.limit is not None)) if there)
    return Note("TOTALS_SHOWN", f"the row {TOTAL} counts the rows shown (after {cut}) alone, computed again from their rows, not added up; a trim leaves out there the "
                                "outliers found over every row, shown or not, and @total reads every row")
