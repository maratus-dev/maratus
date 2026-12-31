"""The small types the statement is assembled from: a scan of a fact (Scan), the parts and lookups that make the answer's rows or give
values to them, and the drill that replaces the answer (statement.py)."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import NamedTuple, Protocol, TypeAlias

from sqlglot import exp

from .builder import _Builder
from .dialect import DuckDB
from .orphans import Hoisted
from .request import Compiled
from .resolve import Inst


@dataclass(frozen=True, slots=True)
class Drafted:
    """A request compiled, its statement and its probe's still trees: an experiment's answer is written around them."""
    statement: exp.Expr
    probe: exp.Expr | None
    rest: Compiled                       # everything else of the answer (its `sql`, its probe's, empty)
    counted: Hoisted | None = None        # of the answer for one value of a parameter: what its notes need counted, for the statement of them all

    def finished(self, d: DuckDB) -> Compiled:
        """The answer in the dialect's SQL. It takes the trees over (dialect.finish changes them in place)."""
        probe = self.rest.probe
        if probe is not None and self.probe is not None:
            probe = replace(probe, sql=d.finish(self.probe))
        return replace(self.rest, sql=d.finish(self.statement), probe=probe)


@dataclass(frozen=True, slots=True)
class Merged:
    """The groups merged into one row: the small ones (min_group), or those `others` does not keep."""
    told_by: int                         # how many keys of `by` are the answer's (an inner statement has those of `per` after them)
    emptied: list[int]                   # the positions of `by` the merge empties (not the calendar's)
    told: list[int]                      # the positions whose values tell a group: every key of the answer (min_group), or the merged ones
    keeps: bool                          # `others`: the CTE lists the groups kept, not those merged
    alone: bool = False                  # `totals: shown`: the groups listed are merged into one row, and no other is read

    @property
    def word(self) -> str:
        """The key of the request, or of the model, that merges them."""
        return "totals" if self.alone else "others" if self.keeps else "min_group"

    @property
    def cte(self) -> str:
        """The CTE that lists the groups."""
        return "kept" if self.keeps else "small"


Trim: TypeAlias = tuple[str, Inst]         # a trim or a cap of the model, and the instance it ranks by


@dataclass(frozen=True, slots=True)
class Trims:
    """The outlier trims of the statement's instances."""
    names: dict[Trim, str]               # the CTE of the outliers of each
    ranks: dict[Trim, Inst]              # the ranking instance as it ranks: not by a step of life
    pools: dict[Trim, Trim]              # the pairs whose threshold is pooled: the two sides of a comparison
    scored: frozenset[Trim]              # those only ranked, for the other side's threshold: no instance here is cut by them

    def partner(self, trim: Trim) -> str | None:
        """The CTE of the other side a threshold is pooled with."""
        return self.names[self.pools[trim]] if trim in self.pools else None


class Scan(NamedTuple):
    """What instances share to be read in one scan of their fact (one part): the same rows, keys and conditions (trees,
    equal when they are written alike)."""
    fact: str
    source: exp.Expr                     # the FROM item the rows come from: a CTE, or a rollup's rows
    keys: tuple[tuple[int, exp.Expr], ...]    # (position in `by`, the key)
    conds: tuple[exp.Expr, ...]
    trim: Trim | None
    rows_of_answer: bool                 # its keys make rows of the answer (else it only gives values to rows: a lookup)
    per: exp.Expr | None                 # nested: the entity or the dimension the measure is computed per, then aggregated
    funnel: tuple[str, bool] | None      # the funnel whose steps it counts, and whether `period` picks its starts
    entity_level: bool = False           # a sample's scaled instances with an interval: summed up per entity first (samples.py)


class Part(NamedTuple):
    """A CTE whose rows are rows of the answer (keys k0, k1, ...), with the instances it computes."""
    name: str
    members: list[Inst]


class Drill(Protocol):
    """Instead of the answer: the rows of one fact behind a cell of it (drill.py), read where its parts would aggregate them."""
    @property
    def fact(self) -> str: ...

    @property
    def columns(self) -> tuple[str, ...]:
        """Dimensions the rows show, read in the rows of `fact`."""
        ...

    def rows(self, b: _Builder, groups: dict[Scan, list[Inst]], trims: Trims, ctes: list[exp.CTE]) -> exp.Expr:
        """The statement: the CTEs so far, then the rows of the scan that reads the cell's measure."""
        ...


class Lookup(NamedTuple):
    """A CTE that gives values to the answer's rows by the keys it keeps (`js`, positions in `by`; none: one row)."""
    name: str
    members: list[Inst]
    js: list[int]


def reads_cte(source: exp.Expr, name: str) -> bool:
    """Whether a scan's FROM item is the CTE of this name."""
    return isinstance(source, exp.Table) and source.name == name
