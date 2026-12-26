"""What each database's sketches can do (`approximate` in a request; docs/design/sketches.md): how far a sketch's answer
may be off, as the database documents it or as measured here, and which sketches it has not. A figure nobody states is
None: the answer then has no interval, and its note says why."""
from __future__ import annotations

from dataclasses import dataclass

SUMMARY = 200          # the accuracy of ClickHouse's quantileGK: a rank within 1 / 200 of the values


MIN_VALUES = 500       # a quantile's interval is shown in a group of this many values or more: in a smaller one the sketch keeps
                       # each value, and the ways to read between two neighbours differ by up to half a rank


@dataclass(frozen=True, slots=True)
class Sketches:
    """`count_error`: the half width of a distinct count's 95 % interval, relative (1.96 standard errors); a count up to
    `count_exact_to` is exact. `quantiles`: how a quantile sketch is named in a note, None: the database has none.
    `rank_floor`, `rank_spread`: how far the rank of its value may be from the one asked for (rank_error). `merges`: a
    sketch of a day's distinct values can be kept and added up over the days of a window."""
    count_error: float | None = None
    count_exact_to: int = 0
    quantiles: str | None = None
    rank_floor: float | None = None
    rank_spread: float = 0.0
    merges: bool = False

    def rank_error(self, q: float) -> float | None:
        """How far the rank of the sketch's quantile q may be from q, as a part of the values, in a group of MIN_VALUES or
        more; None: nobody states it. A t-digest is finer towards the ends: its error goes with sqrt(q (1 - q))."""
        return None if self.rank_floor is None else self.rank_floor + self.rank_spread * (q * (1 - q)) ** 0.5


HALF_RANK = 1 / MIN_VALUES     # ... of the smallest group shown: a value of the data, where an exact quantile lies between two
# measured on DuckDB 2.0.1 (docs/design/sketches.md, "Measured"): HyperLogLog's standard error 2.2 % on counts up to
# 1000, 3.5 % at worst (20 000); the t-digest's rank off by 0.5 % of the values at the median, 0.2 % at 0.01 and 0.99, and
# three times that where many values are equal (prices): a digest reads between two values, across a tie
DUCKDB = Sketches(1.96 * 0.035, quantiles="approx_quantile, a t-digest", rank_floor=0.003, rank_spread=0.03)
# uniq keeps up to 65 536 hashes, then a sample of them: a standard error of 1 / sqrt(65 536); quantileGK(200, q)
# (Greenwald and Khanna) keeps the rank within 1 / 200, a bound and not a chance
CLICKHOUSE = Sketches(1.96 / 65_536 ** 0.5, 65_536, "quantilesGK, Greenwald and Khanna's summary", 1 / SUMMARY + HALF_RANK, merges=True)
POSTGRES = Sketches()
PG_DUCKDB = Sketches(DUCKDB.count_error)
TRINO = Sketches(1.96 * 0.023, quantiles="approx_percentile, a t-digest", merges=True)
ORACLE = Sketches(quantiles="APPROX_PERCENTILE", merges=True)
# documented: within 2 % with a probability of 97 %; within 1.33 % of the ranks with one of 99 %
SQL_SERVER = Sketches(0.02, quantiles="APPROX_PERCENTILE_CONT, KLL", rank_floor=0.0133 + HALF_RANK)
