"""Anomalies over a window in a formula (docs/design/anomalies.md): zscore(x, n) is how many sample standard deviations
x stands from the mean of its n rows before along the date (or step) of `by`, zscore(x, n, mad) the same from their
median in median absolute deviations (scaled by 1.4826, robust to the outliers themselves); anomaly(x, n, k) and
anomaly(x, n, k, mad) are true where the score is beyond k either way (with `above` or `below`: on that side only);
expected(x, n[, mad]), expected_low(x, n, k[, mad]) and expected_high(x, n, k[, mad]) are the band of that flag for a
chart: the mean (median) of the window, minus and plus k deviations, with values exactly where the flag has one. The
mean and the deviation are window functions; the median of a window and the median of the deviations from it are not on
every database (PostgreSQL has no ordered-set aggregate over a window, and the deviations depend on each row's own
median), so they are grouped from the pairs (row, a row of its window), as plain aggregates every database has: each
row's value given to the n places after it in its series, so that the answer's rows are read once (ClickHouse plans a
CTE again at every reading).

Everything here is written as trees (sqltree.py)."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Literal, assert_never

from sqlglot import exp

from . import sqltree as t
from .dialect import DuckDB
from .dialect_trees import query_of
from .errors import BadFormula
from .notes import Note
from .sqltree import Piece

WORDS = ("zscore", "anomaly", "expected", "expected_low", "expected_high")
MAD = "mad"
SIDES = ("above", "below")
MAX_WINDOW = 1000
SCALE = 1 / NormalDist().inv_cdf(0.75)       # 1.4826: MAD times it estimates the standard deviation of a normal distribution

Kind = Literal["score", "flag", "expected", "low", "high"]
Side = Literal["both", "above", "below"]


@dataclass(frozen=True, slots=True)
class Anomaly:
    """zscore(x, n[, mad]) (`kind` score), anomaly(x, n, k[, mad][, above | below]) (flag), expected(x, n[, mad]),
    expected_low and expected_high(x, n, k[, mad]) (the band of the flag): x against its `window` rows before; `robust`:
    the median and the median absolute deviation instead of the mean and the sample standard deviation; `side`: the
    flag on one side only."""
    window: int
    threshold: float | None = None
    robust: bool = False
    kind: Kind = "score"
    side: Side = "both"

    @property
    def flag(self) -> bool:
        """Whether the value is true or false (a flag), not a number."""
        return self.kind == "flag"

    def describe(self) -> str:
        mad = ", mad" if self.robust else ""
        centre = "median" if self.robust else "mean"
        spread = (f"{SCALE:.4f} times their median absolute deviation" if self.robust else "their sample standard deviation")
        what = f"x minus the {centre} of the {self.window} rows before it, over {spread}"
        empty = "the window holds fewer than its values or they do not vary (a deviation of 0)"
        k = f"{self.threshold:g}" if self.threshold is not None else ""
        match self.kind:
            case "score":
                return f"zscore(..., {self.window}{mad}): {what} (the row itself not among them); empty where {empty}"
            case "flag":
                side = "" if self.side == "both" else f", {self.side}"
                beyond = {"both": f"above {k} or below -{k}", "above": f"above {k}", "below": f"below -{k}"}[self.side]
                return (f"anomaly(..., {self.window}, {k}{mad}{side}): true where {what} (the row itself not among them) is {beyond}, false where "
                        f"it is not, empty where {empty}")
            case "expected" | "low" | "high":
                name = {"expected": "expected", "low": "expected_low", "high": "expected_high"}[self.kind]
                args = f"{self.window}{', ' + k if self.kind != 'expected' else ''}{mad}"
                band = "" if self.kind == "expected" else f" {'minus' if self.kind == 'low' else 'plus'} {k} times {spread.removeprefix('their ')}"
                return (f"{name}(..., {args}): the {centre} of the {self.window} rows before the row (not the row itself){band}, the band "
                        f"of anomaly(...); a value exactly where that flag has one: empty where x is, or {empty}")
            case _:
                assert_never(self.kind)


def anomaly_of(name: str, args: list[exp.Expr]) -> Anomaly:
    """The anomaly of zscore(x, n[, mad]), anomaly(x, n, k[, mad][, above | below]), expected(x, n[, mad]),
    expected_low(x, n, k[, mad]) and expected_high from the arguments after x; BadFormula when they are not."""
    kind: Kind = {"zscore": "score", "anomaly": "flag", "expected": "expected", "expected_low": "low", "expected_high": "high"}[name]  # type: ignore[assignment]
    takes_k = kind in ("flag", "low", "high")
    usage = (f"{name}(x, n{', k' if takes_k else ''}[, mad]{'[, above | below]' if kind == 'flag' else ''}): n the rows before (2 to {MAX_WINDOW})"
             + (", k the threshold (a number above 0)" if takes_k else "") + ", mad for the median and the median absolute deviation"
             + (", above or below for one side only" if kind == "flag" else ""))
    words: list[str] = []
    while args and isinstance(args[-1], exp.Column) and not args[-1].table and args[-1].name.lower() in (MAD, *SIDES):
        words.append(args[-1].name.lower())
        args = args[:-1]
    sides = [w for w in words if w in SIDES]
    if len(words) != len(set(words)) or len(sides) > 1 or (sides and kind != "flag"):
        raise BadFormula(usage)
    side: Side = "above" if sides == ["above"] else "below" if sides == ["below"] else "both"
    if len(args) != (2 if takes_k else 1):
        raise BadFormula(usage)
    n = args[0]
    if not (isinstance(n, exp.Literal) and not n.is_string and n.this.isdigit() and 2 <= int(n.this) <= MAX_WINDOW):
        raise BadFormula(usage)
    k = None
    if takes_k:
        t = args[1]
        try:
            k = float(t.this) if isinstance(t, exp.Literal) and not t.is_string else None
        except ValueError:
            k = None
        if k is None or not k > 0:
            raise BadFormula(usage)
    return Anomaly(int(n.this), k, MAD in words, kind, side)


@dataclass(frozen=True, slots=True)
class Medians:
    """The CTEs of a robust score (trees): each row's window as pairs, its median and count, the median of the deviations
    from it; `columns` are joined to the rows by the other keys of `by` and the row's place in its series (median, count,
    deviation)."""
    ctes: tuple[exp.CTE, ...]
    names: tuple[str, str, str]              # the CTEs of the median (and count) and of the deviation, and their prefix
    columns: tuple[str, str, str]
    others: tuple[str, ...]                  # the keys of `by` but the one the window goes along
    place: str                               # the row's place in its series


def anomaly_sql_t(a: Anomaly, v: Piece, partition: Sequence[Piece], along: str, others: Sequence[str], hidden: list[exp.Expr],
                  medians: list[Medians], d: DuckDB, numbers: Piece) -> exp.Expr:
    """The score, the flag or a line of its band in a row of the answer, as a tree: x (`v`) against the n rows before it
    along `along` with the same other keys (`partition`: the keys of PARTITION BY). The robust one adds to `hidden` the
    value and the row's place, and to `medians` the CTEs over them (`numbers`: a query of 0, 1, ... in a column n, as
    builder/sql.py's `count_to_t`). The band (expected, expected_low, expected_high) has a value exactly where the score
    has one."""

    def x() -> exp.Expr:
        return t.cast(t.fresh(v), "DOUBLE")

    def along_col() -> exp.Column:
        return t.col(along, quoted=False)

    if not a.robust:
        def running(fn: exp.Expr) -> exp.Window:
            return t.framed(fn, partition, [t.ordered(along_col())], (a.window, "PRECEDING", 1, "PRECEDING"))

        def ok() -> exp.Expr:
            return t.and_(t.compare(running(t.agg("count", x())), "=", t.lit(a.window)),
                          t.compare(running(t.agg("max", x())), ">", running(t.agg("min", x()))))

        def centre() -> exp.Expr:
            return running(t.agg("avg", x()))

        def spread() -> exp.Expr:
            return running(t.func("stddev_samp", x()))

        def z() -> exp.Expr:
            return t.case([(ok(), t.div(t.paren(t.minus(x(), centre())), spread()))])
    else:
        i = len(hidden)
        val, place = f"__an{i}v", f"__an{i}r"
        hidden += [t.alias(x(), val, quoted=False),
                   t.alias(t.framed(t.func("row_number"), partition, [t.ordered(along_col())]), place, quoted=False)]
        p, m, dd = f"an{i}p", f"an{i}m", f"an{i}d"
        series = [*others, place]
        cols = (f"__an{i}m", f"__an{i}c", f"__an{i}d")

        def named() -> list[exp.Expr]:
            return [t.alias(t.col(k, "p", quoted=False), k, quoted=False) for k in series]

        def by() -> list[exp.Column]:
            return [t.col(k, "p", quoted=False) for k in series]

        count_to = query_of(t.tree_of(numbers)) if isinstance(numbers, str) else query_of(numbers)
        inner = t.select([t.col("n", quoted=False)], t.scalar(count_to), where=t.between(t.col("n", quoted=False), t.lit(1), t.lit(a.window)))
        pairs_cols = [*(t.alias(t.col(k, "b", quoted=False), k, quoted=False) for k in others),
                      t.alias(t.plus(t.col(place, "b", quoted=False), t.col("n", "o", quoted=False)), place, quoted=False),
                      t.alias(t.col(val, "b", quoted=False), "v", quoted=False)]
        pairs = t.select(pairs_cols, t.table("w", "b"), joins=[t.join(t.subquery(inner, "o"), how="CROSS")])
        middle = t.select([*named(), t.alias(d.quantile_t(t.col("v", "p", quoted=False), 0.5), "m", quoted=False),
                           t.alias(t.agg("count", t.col("v", "p", quoted=False)), "c", quoted=False)], t.table(p, "p"), group_by=by())
        distance = t.func("abs", t.minus(t.col("v", "p", quoted=False), t.col("m", m, quoted=False)))
        on = t.and_(*(d.same_t(t.col(k, "p", quoted=False), t.col(k, m, quoted=False)) for k in others),
                    t.compare(t.col(place, "p", quoted=False), "=", t.col(place, m, quoted=False)))
        spread_body = t.select([*named(), t.alias(d.quantile_t(distance, 0.5), "d", quoted=False)], t.table(p, "p"), joins=[t.join(t.table(m), on)],
                               group_by=by())
        medians.append(Medians((t.cte(p, pairs), t.cte(m, middle), t.cte(dd, spread_body)), (m, dd, f"__an{i}"), cols, tuple(others), place))

        def ok() -> exp.Expr:
            return t.and_(t.compare(t.col(cols[1], quoted=False), "=", t.lit(a.window)), t.compare(t.col(cols[2], quoted=False), ">", t.lit(0)))

        def centre() -> exp.Expr:
            return t.col(cols[0], quoted=False)

        def spread() -> exp.Expr:
            return t.times(t.lit(SCALE), t.col(cols[2], quoted=False))

        def z() -> exp.Expr:
            return t.case([(t.compare(t.col(cols[1], quoted=False), "=", t.lit(a.window)),
                            t.div(t.paren(t.minus(x(), t.col(cols[0], quoted=False))), t.func("nullif", spread(), t.lit(0))))])

    match a.kind:
        case "score":
            return z()
        case "flag":
            assert a.threshold is not None
            k = a.threshold

            def beyond() -> exp.Expr:
                score = t.func("round", z(), t.lit(9))         # one equal to k is not beyond it, whatever its last bit: a window of doubles gives 1.5000000000000004 for 1.5
                match a.side:
                    case "both":
                        return t.compare(t.func("abs", score), ">", t.lit(k))
                    case "above":
                        return t.compare(score, ">", t.lit(k))
                    case "below":
                        return t.compare(score, "<", t.lit(-k))
                    case _:
                        assert_never(a.side)

            return t.case([(t.not_(t.is_null(t.paren(z()))), beyond())])
        case "expected" | "low" | "high":
            kind, threshold = a.kind, a.threshold

            def band() -> exp.Expr:
                if kind == "expected":
                    return centre()
                assert threshold is not None
                edge = t.times(t.lit(threshold), spread())
                return t.minus(centre(), edge) if kind == "low" else t.plus(centre(), edge)

            return t.case([(t.and_(ok(), t.not_(t.is_null(x()))), band())])
        case _:
            assert_never(a.kind)


def with_medians_t(medians: Sequence[Medians], columns: Sequence[str], d: DuckDB) -> list[exp.CTE]:
    """The CTEs of the robust scores, then w2: the rows of w with each one's median, count and deviation joined by the
    other keys and the place in the series (trees). `columns`: the rows' columns of `w` as the builder names them."""
    joins: list[exp.Join] = []
    added: list[exp.Expr] = []
    for md in medians:
        for c in md.names[:2]:
            on = t.and_(*(d.same_t(t.col(k, "w", quoted=False), t.col(k, c, quoted=False)) for k in md.others),
                        t.compare(t.col(md.place, "w", quoted=False), "=", t.col(md.place, c, quoted=False)))
            joins.append(t.join(t.table(c), on, "LEFT"))
        added += [t.alias(t.col(col, md.names[j], quoted=False), md.columns[k], quoted=False) for j, col, k in ((0, "m", 0), (0, "c", 1), (1, "d", 2))]
    body = t.select([*(t.aliased(t.column(c, "w"), c) for c in columns), *added], t.table("w"), joins=joins)
    return [*(c for md in medians for c in md.ctes), t.cte("w2", body)]


def anomaly_note(a: Anomaly, along: str) -> Note:
    """How a score or a flag was decided."""
    return Note("ANOMALY", f"{a.describe()}; the rows before go along {along}, for each value of the other keys of `by`")
