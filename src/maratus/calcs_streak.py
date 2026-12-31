"""streak(c), current_streak(c): for how many periods in a row a condition has held (docs/design/streaks.md, SEMANTICS section 5).

Gaps and islands, over the calendar and not over the rows: a run goes on from one row to the next only where the next row is the next period (the
next step of life), so a month without rows ends it. A step before the windows computes the condition of each row as 1, 0 or empty (`__sk<n>`:
empty too where the row's period is not whole, as for a score); the next one numbers the rows of each series and marks those a run
begins in (`__sk<n>r`, `__sk<n>s`); the length is the distance to the last such mark, so no window reads a window, and nothing is joined."""
from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from itertools import pairwise

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .calc_words import CalcCall, _calc
from .calcs_along import NAMED
from .calcs_along import series as series_of
from .dates import _start
from .errors import Conflict
from .model.units import RUNS
from .notes import Note
from .request_keys import Key
from .resolve import Inst, _show

READS = "reads"          # the key of a node's meta that holds the instances of its condition
INSIDE = ("running", "first", "previous", "next", "rank", "average", "complete", "elapsed")      # calculations that are one window: a condition may hold them


def _condition(e: exp.Expr) -> bool:
    """Whether an expression is true or false: a comparison, AND, OR, NOT, a flag such as complete(...), or a CASE of such branches."""
    e = e.unnest()
    if isinstance(e, exp.Case):
        parts = [*(i.args["true"] for i in e.args["ifs"]), *([e.args["default"]] if e.args.get("default") else [])]
        some = [p for p in parts if not isinstance(p.unnest(), exp.Null)]
        return bool(some) and all(_condition(p) for p in some)
    return isinstance(e, (exp.Predicate, exp.Connector, exp.Not, exp.Boolean)) or ((c := _calc(e)) is not None and c.kind == "complete")


def mark_reads(exprs: Sequence[tuple[str, exp.Expr]], insts: Mapping[Inst, str]) -> None:
    """Writes on each streak the instances its condition reads, before the steps that put an empty value in place of a measure nothing is known of:
    the last whole period is that of all of them (the note stays with the node through its copies)."""
    of = {a: i for i, a in insts.items()}
    for _, e in exprs:
        for node in e.find_all(exp.Anonymous):
            if node.name.lower() in RUNS and node.expressions:
                node.meta[READS] = tuple(dict.fromkeys(of[col.name] for col in node.expressions[0].find_all(exp.Column) if not col.table and col.name in of))


def refused(c: CalcCall, word: str) -> None:
    if not _condition(c.x):
        raise Conflict(f"{word}(x): x is a condition, true or false in each row: {word}(late_share > 0.3), not a number")
    held = [k for n in c.x.walk() if (k := _calc(n)) is not None]
    if bad := [k.kind for k in held if k.kind not in INSIDE or k.levels]:
        raise Conflict(f"{word}(x): the condition may hold {', '.join(INSIDE)}, not {bad[0]}")


def streak_sql_t(c: CalcCall, b: _Builder, by: Sequence[Key], keys: Sequence[str], j: int, x: exp.Expr, whole: Sequence[exp.Expr], read: Sequence[Inst],
                 also: Sequence[str], pre: list[exp.Expr], hidden: list[exp.Expr]) -> exp.Expr:
    """The length of the run in a row, as a tree over the columns it adds to `pre` and `hidden`. `keys`: the columns of `by`, `j` the one it goes
    along (`by`: with the periods its keys tell together); `x`: the condition with its own calculations written; `whole`: the conditions under which the row's period is whole; `read`: the
    instances the condition reads; `also`: columns that tell apart copies of the rows."""
    word = "current_streak" if c.current else "streak"
    key, d = by[j], b.d

    lines = series_of(by, j, b.m.calendar)

    def k() -> exp.Expr:
        return t.col(keys[j], quoted=False)

    def series() -> list[exp.Expr]:
        """Every other key but the ones this key tells (its quarter, its number in the year): a run goes on over them."""
        return [*(t.col(o, quoted=False) for i, o in enumerate(keys) if i in lines and not o.startswith(NAMED)), *(t.col(a, quoted=False) for a in also)]

    def before(column: exp.Expr) -> exp.Expr:
        return t.framed(t.agg("max", column), series(), [t.ordered(k())], (1, "PRECEDING", 1, "PRECEDING"))

    def numbered() -> exp.Expr:
        return t.window(t.func("row_number"), series(), [t.ordered(k())])

    def held(value: int) -> exp.Expr:
        return t.compare(t.col(ok, quoted=False), "=", t.lit(value))

    known = [t.not_(t.is_null(k())), *whole]
    holds = t.case([(t.and_(*known, t.paren(x)), t.lit(1)), (t.and_(*(t.fresh(w) for w in known), t.not_(t.paren(t.fresh(x)))), t.lit(0))])
    n = next((i for i, had in enumerate(pre) if had.alias == f"__sk{i}" and had.this == holds), len(pre))       # the same condition again: its columns are there
    ok, place, start = (f"__sk{n}{s}" for s in ("", "r", "s"))
    if n == len(pre):
        pre.append(t.alias(holds, ok, quoted=False))
        next_to = d.trunc_t(key.grain, d.shift_t(k(), -1, "day")) if key.calendar else step_before_t(key, k())
        goes_on = t.and_(t.compare(before(t.col(ok, quoted=False)), "=", t.lit(1)), t.compare(before(k()), "=", next_to))
        hidden.append(t.alias(numbered(), place, quoted=False))
        hidden.append(t.alias(t.case([(held(1), t.case([(goes_on, t.lit(None))], numbered()))]), start, quoted=False))
    if not c.current:
        since = t.window(t.agg("max", t.col(start, quoted=False)), series(), [t.ordered(k())], "running")
        length = t.plus(t.minus(t.col(place, quoted=False), since), t.lit(1))
        return t.cast(t.case([(held(1), length), (held(0), t.lit(0))]), "INTEGER")
    if moved := next((i for i in read if i.shift is not None and i.shift[0] > 0), None):
        raise Conflict(f"{word}(...) over {_show(moved)}, which shows later periods, is not built: its last whole period is another one")

    first, day = b.first_open_t(list(read), key.grain)      # the first period that is not whole: the one before it is the last whole one
    ends = d.date_t(_start(key.grain, day - dt.timedelta(days=1), b.m.calendar)) if day else d.trunc_t(key.grain, d.shift_t(first, -1, "day"))

    def last() -> exp.Expr:
        return t.compare(k(), "=", t.fresh(ends))

    def over(value: exp.Expr) -> exp.Expr:
        return t.window(t.agg("max", value), series())

    starts = [s[0] for i in read if (s := b.span(i)) is not None]
    if starts and day and _start(key.grain, day - dt.timedelta(days=1), b.m.calendar) < max(starts):
        return exp.cast(exp.Null(), "INTEGER")          # no period of `period` is over: nothing says whether the condition holds now
    end = over(t.case([(t.and_(last(), held(1)), t.col(place, quoted=False))]))
    unknown = over(t.case([(t.and_(last(), t.is_null(t.col(ok, quoted=False))), t.lit(1))]))
    length = t.plus(t.minus(end, over(t.col(start, quoted=False))), t.lit(1))
    never = t.and_(t.is_null(over(t.col(ok, quoted=False))), t.not_(t.is_null(over(t.case([(t.and_(*(t.fresh(w) for w in known)), t.lit(1))])))))       # rows, and in none a word on c
    early = [(t.compare(t.fresh(ends), "<", d.date_t(max(starts))), t.lit(None))] if starts and not day else []         # a fact's own last day of data: read in the statement
    return t.cast(t.case([*early, (t.or_(t.compare(unknown, "=", t.lit(1)), t.paren(never)), t.lit(None)), (t.not_(t.is_null(t.fresh(end))), length)], t.lit(0)), "INTEGER")


def step_before_t(key: Key, k: exp.Expr) -> exp.Expr:
    """The step before the step k of a life or an axis; of brackets, named by their first days, the bracket that ends the day before it starts."""
    if not isinstance(key.step, tuple):
        return t.minus(k, t.lit(1))
    pairs = [(t.lit(first), t.lit(start)) for (start, last), (first, _) in pairwise(key.step) if last is not None and last + 1 == first]
    return t.case_of(k, pairs) if pairs else t.cast(exp.Null(), "INTEGER")


def period_note(b: _Builder, key: Key, word: str, read: Sequence[Inst]) -> Note | None:
    """The note that the runs are counted from the start of `period`: one that began before it is longer than it shows."""
    span = next((s for i in read if (s := b.span(i)) is not None), None)
    if span is None or key.kind != "date":
        return None
    return Note("STREAK_FROM_PERIOD", f"{word}(...): a run that began before {span[0]}, where `period` starts, is counted from there; start `period` earlier to count it whole")
