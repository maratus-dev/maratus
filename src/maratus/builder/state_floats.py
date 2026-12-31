"""The sum of a state's rows on a day without a subtraction, for numbers a running total of starts less ends does not hold exactly.

Adding a DOUBLE at a row's start and taking it away at its end leaves a remainder: 4.99 + 9.99 + 19.99 less each of them is -3.55e-15, not 0, and
1.2 beside a row of 1e17 is 0 once that one has ended. Two ways out, both in one pass over the rows (docs/design/intervals.md):

- a double of an ordinary size is added up as a DECIMAL(38, 18): each row is rounded once, by itself, so what is taken away is what was added;
- any other value (a very large or a very small one, NaN, an infinity, a column whose type nobody told) is added up in blocks. The days read are
  halved, and the halves halved again, down to one day. A row that holds from day a to day b lies in one block whose middle is between the two: it
  holds from a to the end of the left half, and from the start of the right half to b. So its value is met twice, as its start and its end are, and a
  day adds up, of each block it lies in, the rows that started by it (left) or have not ended before it (right): only rows held on the day."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlglot import exp

from .. import sqltree as t
from ..dialect import DuckDB
from ..model import Fact, Model, Number
from ..number_kinds import number_of
from ..savings import saves
from .moments import _alias, _col

HALVES = (0, *(2 ** k for k in range(17)))        # the days of half a block (0: a block of one day): the calendar of a state has at most 100,000 days
LEAST, MOST = 0.01, 1e9        # 18 places hold a double from LEAST on as nearly as the double itself is; 10^11 rows of MOST fit in DECIMAL(38, 18)


def held_as(model: Model, f: Fact, expr: str) -> Number | None:
    """How the values a state adds up are held: exactly, as doubles, or None: not known."""
    return number_of(expr, model.numbers.get(f.table, {}), f.table) if saves("starts_less_ends") else None


def _fits(v: Callable[[], exp.Expr]) -> exp.Expr:
    return t.or_(t.compare(v(), "=", t.lit(0)), t.between(t.func("abs", v()), t.lit(LEAST), t.lit(int(MOST))))


def fixed_t(v: Callable[[], exp.Expr]) -> exp.Expr:
    """A double's value for the running total: 0 where it is empty or does not fit."""
    return t.case([(_fits(v), t.cast(v(), "DECIMAL(38, 18)"))], t.lit(0))


def rest_t(v: Callable[[], exp.Expr]) -> exp.Expr:
    """What the running total does not hold of a double: the value itself where it does not fit, else empty."""
    return t.case([(_fits(v), exp.Null())], v())


@dataclass(frozen=True, slots=True)
class Held:
    """The rows of a state read on one day of each piece."""
    name: str                            # of the state's CTE
    rows: str                            # the CTE of its rows, read as r
    group: Sequence[str]                 # the columns the totals are kept apart by
    start: Callable[[], exp.Expr]        # the first and the last day a row is held at the end of (empty: it is open)
    eve: Callable[[], exp.Expr]
    held: Callable[[], exp.Expr]
    pieces: str                          # the CTE of the calendar's pieces, read as sg
    at: Callable[[], exp.Expr]           # the day a piece is read on, and the day it is named by
    day: Callable[[], exp.Expr]


def _c(n: str, table: str | None = None) -> exp.Column:
    return t.col(n, table, quoted=False)


def _as(x: exp.Expr, n: str) -> exp.Alias:
    return t.alias(x, n, quoted=False)


def _block(day: exp.Expr, half: exp.Expr) -> exp.Expr:
    """The number of the half (or of the single day) a day lies in, by the days of half a block."""
    size = t.case([(t.compare(half, "=", t.lit(0)), t.lit(1))], t.fresh(half))
    return t.cast(t.func("floor", t.div(t.cast(day, "DOUBLE"), size)), "INTEGER")


def blocks_t(d: DuckDB, h: Held, vals: Sequence[tuple[str, exp.Expr]]) -> list[exp.CTE]:
    """CTEs whose last one (<name>_h) has the sums `vals` (name, SQL over r) of the rows held on the day of each piece, by the group and __date, no
    row where none has a value."""
    names = [n for n, _ in vals]
    bounds, cut, ends, met = f"{h.name}_b", f"{h.name}_r", f"{h.name}_e", f"{h.name}_m"

    def g(table: str) -> list[exp.Expr]:
        return [_alias(_col(c, table), c) for c in h.group]

    def vs(table: str) -> list[exp.Expr]:
        return [_as(_c(n, table), n) for n in names]
    out = [t.cte(bounds, t.select([_as(t.agg("min", h.at()), "lo"), _as(t.agg("max", h.at()), "hi")], t.table(h.pieces, "sg")))]
    # the days each row is held on, of those from the first read to the last, counted from the first: a .. b
    first = t.case([(t.compare(h.start(), "<", _c("lo", "b")), _c("lo", "b"))], h.start())
    last = t.case([(t.or_(t.is_null(h.eve()), t.compare(h.eve(), ">", _c("hi", "b"))), _c("hi", "b"))], h.eve())
    where = t.and_(h.held(), t.compare(h.start(), "<=", _c("hi", "b")), t.paren(t.or_(t.is_null(h.eve()), t.compare(h.eve(), ">=", _c("lo", "b")))),
                   t.paren(t.or_(*(t.not_(t.is_null(t.paren(t.fresh(e)))) for _, e in vals))))
    days = t.select([*g("r"), _as(d.days_t(first, _c("lo", "b")), "__a"), _as(d.days_t(last, _c("lo", "b")), "__z"),
                     *(_as(t.fresh(e), n) for n, e in vals)], t.table(h.rows, "r"), joins=[t.join(t.table(bounds, "b"), how="CROSS")], where=where)
    span = [*h.group, "__a", "__z"]
    spans = t.select([*(_alias(_col(c, "s"), c) for c in span), *(_as(t.agg("sum", _c(n, "s")), n) for n in names)], t.subquery(days, "s"), group_by=[_col(c, "s") for c in span])

    def lies(day: str, size: int) -> exp.Expr:
        return t.func("floor", t.div(t.cast(_c(day, "q"), "DOUBLE"), t.lit(size)))
    half = t.case([(t.compare(_c("__a", "q"), "=", _c("__z", "q")), t.lit(0)),
                   *((t.compare(lies("__a", 2 * w), "=", lies("__z", 2 * w)), t.lit(w)) for w in HALVES[1:])])
    out.append(t.cte(cut, t.select([*g("q"), _as(_c("__a", "q"), "__a"), _as(_c("__z", "q"), "__z"), _as(half, "__w"), *vs("q")], t.subquery(spans, "q"))))
    # each row in the left half by its first day, in the right half by its last one, counted down
    left = t.select([*g("r"), _as(_c("__w", "r"), "__w"), _as(_block(_c("__a", "r"), _c("__w", "r")), "__i"), _as(t.lit(1), "__s"), _as(_c("__a", "r"), "__o"),
                     *vs("r")], t.table(cut, "r"))
    right = t.select([*g("r"), _as(_c("__w", "r"), "__w"), _as(_block(_c("__z", "r"), _c("__w", "r")), "__i"), _as(t.neg(t.lit(1)), "__s"),
                      _as(t.neg(_c("__z", "r")), "__o"), *vs("r")], t.table(cut, "r"), where=t.compare(_c("__w", "r"), ">", t.lit(0)))
    place = [*h.group, "__w", "__i", "__s"]
    out.append(t.cte(ends, t.select([*(_alias(_col(c, "u"), c) for c in [*place, "__o"]), *(_as(t.agg("sum", _c(n, "u")), n) for n in names)],
                                    t.subquery(t.union_all([left, right]), "u"), group_by=[_col(c, "u") for c in [*place, "__o"]])))
    # each day read in the blocks it lies in that have a row
    read = t.select([_as(h.day(), "__date"), _as(d.days_t(h.at(), _c("lo", "b")), "__t"), _as(_c("n", "n"), "__w")], t.table(h.pieces, "sg"),
                    joins=[t.join(t.table(bounds, "b"), how="CROSS"), t.join(t.table("__n", "n"), how="CROSS")],
                    where=t.one_of(_c("n", "n"), [t.lit(w) for w in HALVES]))
    placed = t.select([_as(_c("__date", "p"), "__date"), _as(_c("__t", "p"), "__t"), _as(_c("__w", "p"), "__w"), _as(_block(_c("__t", "p"), _c("__w", "p")), "__i")],
                      t.subquery(read, "p"))
    known = t.select([_alias(_col(c, "e"), c) for c in place], t.table(ends, "e"), distinct=True)
    reads = t.select([*(_alias(_col(c, "x"), c) for c in place), _as(t.times(_c("__s", "x"), _c("__t", "p")), "__o"), _as(t.lit(1), "__k"),
                      _as(_c("__date", "p"), "__date"), *(_as(t.lit(None), n) for n in names)], t.subquery(known, "x"),
                     joins=[t.join(t.subquery(placed, "p"), t.and_(t.compare(_c("__w", "p"), "=", _c("__w", "x")), t.compare(_c("__i", "p"), "=", _c("__i", "x"))))])
    changes = t.select([*(_alias(_col(c, "e"), c) for c in [*place, "__o"]), _as(t.lit(0), "__k"), _as(t.cast(exp.Null(), "DATE"), "__date"), *vs("e")],
                       t.table(ends, "e"))

    def upto(n: str) -> exp.Expr:
        return t.window(t.agg("sum", _c(n, "y")), [_col(c, "y") for c in place], [t.ordered(_c("__o", "y")), t.ordered(_c("__k", "y"))], "running")
    out.append(t.cte(met, t.select([*g("y"), _as(_c("__k", "y"), "__k"), _as(_c("__date", "y"), "__date"), *(_as(upto(n), n) for n in names)],
                                   t.subquery(t.union_all([changes, reads]), "y"))))
    out.append(t.cte(f"{h.name}_h", t.select([*g("w"), _as(_c("__date", "w"), "__date"), *(_as(t.agg("sum", _c(n, "w")), n) for n in names)], t.table(met, "w"),
                                             where=t.compare(_c("__k", "w"), "=", t.lit(1)), group_by=[*(_col(c, "w") for c in h.group), _c("__date", "w")])))
    return out
