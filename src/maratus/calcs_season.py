"""A season found in the data (docs/design/forecasts.md, "A season found"): forecast(x, n, winters, auto, season, auto) reads
the length of the season off each series' own values, instead of from the grain of its date key. Every length m from 2 up
to a third of the whole periods (60 at most) is fitted as linear_season is, one slope and a level for each place in the
season, and the line alone (m = 1: no season); the one with the smallest corrected Schwarz criterion is kept. All of it
aggregates over the rows of the answer crossed with the lengths: CTEs between the values (`w0`) and the windows over
them (`w`), and `wm`, the rows of w0 with the length found and each row's place in its season."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlglot import exp

from . import sqltree as t
from .sqltree import Piece

if TYPE_CHECKING:
    from .dialect import DuckDB

LONGEST = 60             # periods: the longest season looked for (a year of weeks; a day's season of a month or two)
REPEATS = 3              # a season repeats this many times in the values of its series, or it is not looked for: two could be two events
FLOOR = 1e-9             # a share of the spread left over below this is none: the last bits of sums


@dataclass(frozen=True, slots=True)
class Found:
    """The season one forecast looks for: `n` its number in the statement, over the rows of `source` with the same `others`,
    in the order of `key`, the value fitted `y` where `zone` is 0; `most` the longest length looked for."""
    n: int
    others: tuple[str, ...]
    key: str
    y: str
    zone: str
    most: int

    @property
    def length(self) -> str:
        """The column of the length found in the rows of the answer (1: no season found)."""
        return f"__sn{self.n}m"

    @property
    def x(self) -> str:
        """The column of each row's place in its series (1, 2, ...), every row counting."""
        return f"__sn{self.n}x"

    @property
    def place(self) -> str:
        """The column of each row's place in its season (0 .. m - 1, from the first row of the series)."""
        return f"__sn{self.n}p"

    @property
    def columns(self) -> tuple[str, ...]:
        return (self.x, self.length, self.place)

    def shown(self) -> exp.Expr:
        """The length as the answer shows it: empty where no season was found."""
        return t.func("nullif", _col(self.length), t.lit(1))


def longest(whole: int) -> int:
    """The longest season looked for in so many whole periods; below 2 there is none to look for."""
    return min(LONGEST, whole // REPEATS)


def _col(name: str, table: str | None = None) -> exp.Column:
    return t.col(name, table, quoted=False)


def _as(x: Piece, name: str) -> exp.Alias:
    return t.alias(x, name, quoted=False)


def _found_ctes(f: Found, source: str) -> tuple[list[exp.CTE], str]:
    """The CTEs that find one forecast's seasons, and the name of the last: a row for each series, `m` the length."""
    p = f"sn{f.n}"

    def keys() -> list[exp.Expr]:
        return [_col(k) for k in f.others]

    def over(fn: Piece) -> exp.Window:
        return t.window(fn, keys())

    def double(x: Piece) -> exp.Expr:
        return t.cast(x, "DOUBLE")

    def total(x: exp.Expr) -> exp.Expr:
        return t.agg("sum", x)

    rows = t.select([*keys(), _as(double(_col(f.y)), "y"), _as(_col(f.zone), "z"), _as(t.window(t.func("row_number"), keys(), [t.ordered(_col(f.key))]), "x")],
                    t.table(source))
    # the values around their mean, their places around the middle (sums of small numbers lose fewer digits)
    values = t.cte(f"{p}v", t.select(
        [*keys(), _col("x"), _as(t.minus(_col("y"), over(t.agg("avg", _col("y")))), "v"),
         _as(t.minus(double(_col("x")), over(t.agg("avg", double(_col("x"))))), "u"),
         _as(over(t.agg("count", _col("y"))), "n"), _as(over(t.agg("max", t.func("abs", _col("y")))), "peak"),
         _as(t.plus(t.minus(over(t.agg("max", _col("x"))), over(t.agg("min", _col("x")))), t.lit(1)), "span")],
        t.subquery(rows, "q"), where=t.and_(t.compare(_col("z"), "=", t.lit(0)), t.not_(t.is_null(_col("y"))))))
    lengths = t.subquery(t.union_all([t.select([_as(t.lit(m), "m")]) for m in range(1, f.most + 1)]), "c")

    def place() -> exp.Expr:
        return t.mod(t.paren(t.minus(_col("x"), t.lit(1))), _col("m"))

    places = t.cte(f"{p}p", t.select(
        [*keys(), _col("m"), _as(place(), "p"), _as(double(t.agg("count")), "k"), _as(total(_col("u")), "su"), _as(total(_col("v")), "sv"),
         _as(total(t.times(_col("u"), _col("u"))), "uu"), _as(total(t.times(_col("u"), _col("v"))), "uv"), _as(total(t.times(_col("v"), _col("v"))), "vv"),
         _as(double(t.agg("max", _col("n"))), "n"), _as(t.agg("max", _col("peak")), "peak")],
        t.table(f"{p}v"), joins=[t.join(lengths, how="CROSS")],
        where=t.or_(t.compare(_col("m"), "=", t.lit(1)), t.compare(t.times(t.lit(REPEATS), _col("m")), "<=", _col("span"))),
        group_by=[*keys(), _col("m"), place()]))

    def within(a: str, b: str, product: str) -> exp.Expr:       # the sum of products around the means of each place
        return total(t.minus(_col(product), t.div(t.times(_col(a), _col(b)), _col("k"))))

    sums = t.select([*keys(), _col("m"), _as(t.agg("count"), "places"), _as(t.agg("max", _col("n")), "n"), _as(t.agg("max", _col("peak")), "peak"),
                     _as(within("su", "su", "uu"), "xx"), _as(within("su", "sv", "uv"), "xy"), _as(within("sv", "sv", "vv"), "yy"), _as(total(_col("vv")), "whole")],
                    t.table(f"{p}p"), group_by=[*keys(), _col("m")])

    def left() -> exp.Expr:            # what the slope and the levels leave over, as a share of the spread around the mean
        rest = t.minus(_col("yy"), t.func("coalesce", t.div(t.times(_col("xy"), _col("xy")), t.func("nullif", _col("xx"), t.lit(0))), t.lit(0)))
        return t.func("greatest", t.func("round", t.div(t.paren(rest), t.func("nullif", _col("whole"), t.lit(0))), t.lit(9)), t.lit(FLOOR))

    def spare() -> exp.Expr:           # the values less the parameters (m levels, a slope) less two
        return t.minus(t.minus(_col("n"), _col("m")), t.lit(3))

    # n ln(left) + n k ln(n) / (n - k - 2), k = m + 1 (McQuarrie 1999); values equal to 9 digits have no season
    fit = t.times(_col("n"), t.func("ln", left()))
    price = t.div(t.times(t.times(_col("n"), t.paren(t.plus(_col("m"), t.lit(1)))), t.func("ln", _col("n"))), t.paren(spare()))
    flat = t.compare(_col("whole"), "<=", t.times(t.times(t.times(_col("n"), _col("peak")), _col("peak")), t.lit(FLOOR * FLOOR)))
    ranked = t.select([*keys(), _col("m"), _as(t.window(t.func("row_number"), keys(), [t.ordered(t.func("round", t.plus(fit, price), t.lit(9))), t.ordered(_col("m"))]), "k")],
                      t.subquery(sums, "q"),
                      where=t.and_(t.compare(_col("places"), "=", _col("m")), t.compare(spare(), ">", t.lit(0)), t.not_(t.paren(flat))))
    return [values, places, t.cte(f"{p}f", t.select([*keys(), _col("m")], t.subquery(ranked, "q"), where=t.compare(_col("k"), "=", t.lit(1))))], f"{p}f"


def season_ctes_t(found: Sequence[Found], columns: Sequence[str], source: str, d: DuckDB) -> tuple[list[exp.CTE], str]:
    """The CTEs that find the seasons, then wm: the rows of `source` (its `columns` as the builder names them) with each
    forecast's length found (1 where none was), each row's place in its series and in its season."""
    ctes: list[exp.CTE] = []
    numbers: list[exp.Expr] = []
    places: list[exp.Expr] = []
    joins: list[exp.Join] = []
    for f in found:
        more, name = _found_ctes(f, source)
        ctes += more
        on: exp.Expr = t.and_(*(d.same_t(_col(k, source), _col(k, name)) for k in f.others)) if f.others else t.compare(t.lit(1), "=", t.lit(1))
        joins.append(t.join(t.table(name), on, "LEFT"))
        numbers += [_as(t.window(t.func("row_number"), [_col(k, source) for k in f.others], [t.ordered(_col(f.key, source))]), f.x),
                    _as(t.func("coalesce", _col("m", name), t.lit(1)), f.length)]
        places.append(_as(t.mod(t.paren(t.minus(_col(f.x), t.lit(1))), _col(f.length)), f.place))
    inner = t.select([*(t.aliased(t.column(c, source), c) for c in columns), *numbers], t.table(source), joins=joins)
    kept = [*columns, *(c for f in found for c in (f.x, f.length))]
    return [*ctes, t.cte("wm", t.select([*(t.aliased(t.column(c, "q"), c) for c in kept), *places], t.subquery(inner, "q")))], "wm"
