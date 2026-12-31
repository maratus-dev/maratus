"""The objects of a model's dimensions: Dimension with its bins and the rows its measure counts, the Parameter a request
chooses, and the Hierarchy of a role."""
from __future__ import annotations

import datetime as dt
import itertools
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, TypeAlias

from ..formula import columns_in, qualify
from .bin_labels import Labels, WidthLabels, bin_pairs
from .facts import Fact
from .peers import Peers
from .quantile_bins import QuantileBins
from .refs import Counted, Grain, Take, Within

Code: TypeAlias = str | int | float | dt.date      # a value of a column that means there is no answer (`missing` of its table)
ValueType = Literal["any", "date"]       # what a dimension's values are, as far as the model says (`type:`)


@dataclass(frozen=True, slots=True)
class Parameter:
    """A value the request chooses (Looker's `parameter`): one value of the dimension `of` (or any value of the default's
    type), given in the request's `filters` or else `default`, one of `values` when the model lists them (Looker's
    `allowed_value`), read as a literal where the model says: a state per it (the rate of the report currency), and
    `{name}` in a dimension's expr, a measure's expr and where, a modifier's where; with `values`, also as a number of a formula, a funnel's
    within or a trim (model/params.py), and as a key of `by`, a row per value (per_value.py)."""
    name: str
    of: str | None                  # the dimension whose values it takes (currency); None: a value of its own
    default: str | int | float | bool
    description: str = ""
    values: tuple[str | int | float | bool, ...] = ()    # the values a request may choose; () takes any


@dataclass(frozen=True, slots=True)
class FixedDates:
    """The rows a dimension from a measure counts: those dated in these days, both included, up to as_of (`period: [2000-01-01, 2003-12-31]`), whatever the request's period."""
    first: dt.date
    last: dt.date


@dataclass(frozen=True, slots=True)
class AroundRequest:
    """The rows a dimension from a measure counts: whole units around the request's period, up to as_of: from the unit
    `start` units after the one its first day is in, to the unit `end` units after the one its last day is in
    (`{unit: year, from: -2, to: 0}`: the request's year and the two before; DAX's PARALLELPERIOD when start == end)."""
    unit: Grain
    start: int
    end: int


Counting = Counted | FixedDates | AroundRequest   # every row up to as_of, the request's period, dates of its own, around the request's


def counting_spec(c: Counting) -> str | list[str] | dict[str, Any]:
    """A dimension's `period` as the model writes it (for the catalog)."""
    match c:
        case FixedDates(first, last):
            return [str(first), str(last)]
        case AroundRequest(unit, start, end):
            return {"unit": unit, "from": start, "to": end}
        case _:
            return c


@dataclass(frozen=True, slots=True)
class EvenBins:
    """Bins of one width (`bins: {width: 50}`), named by their lower edge: every multiple of the width is an edge, as
    Tableau's and Power BI's bins of a size; with `first` (`from` in the model), the edges are first + k * width, and a
    value below `first` is in the bin below it, minus infinity (as below the first of listed edges)."""
    width: int | float
    first: int | float | None = None


NEAR = 5e-7                 # whole_numbers.py's: half of the last of the 6 places in which a whole number is told


def edge_near(bins: Bins) -> float:
    """How far below an edge a value is still read as on it, by the rule of whole_numbers.py: ten times 0.1 added up are 0.9999999999999999, and 0.3 / 0.1 is
    2.9999999999999996. Half a millionth, and of bins narrower than 1 half a millionth of the narrowest: never a part of a wide bin, 99,999.99 is not 100,000."""
    match bins:
        case EvenBins(width, _):
            return NEAR * min(1.0, width)
        case QuantileBins() | ():
            return 0.0
        case edges:
            sizes = [b - a for a, b in itertools.pairwise(edges)] or [abs(edges[0]) or 1.0]
            return NEAR * min(1.0, *sizes)


def in_tens(width: float, first: float | None) -> tuple[int, int, int] | None:
    """(the width, the first edge, 1) times the power of 10 that makes all three whole; None for whole ones, and for those of more digits than a double holds."""
    w, f = Decimal(repr(width)), Decimal(repr(first or 0))
    places = max(0, *(-int(x.normalize().as_tuple().exponent) for x in (w, f)))
    ten = 10 ** min(places, 16)
    if places == 0 or max(ten, abs(w * ten), abs(f * ten)) >= 2 ** 40:
        return None
    return int(w * ten), int(f * ten), ten


Bins = tuple[float, ...] | EvenBins | QuantileBins      # listed edges (() for no bins), one width, or edges computed from the data


@dataclass(frozen=True, slots=True)
class Dimension:
    name: str
    table: str
    expr: str
    description: str = ""
    measure: str | None = None      # a measure counted per entity ("orders@D30"): the dimension is its value, on the entity
    per: str | None = None          # ... or per value of this dimension (a session): the dimension is on that one's table;
                                    # of a state: the rows in force for the row's value of it (its currency), not its entity's
    per_sql: str = ""               # the expression of `per`, filled when the model is built
    zero: bool = False              # the measure is 0 over no rows (sum, count): a value of `per` without its rows has 0
    synonyms: tuple[str, ...] = ()  # other words people use for it, for an assistant that reads the catalog
    examples: tuple[Any, ...] = ()  # some of its values, as written in the data ("DE"), for filters an assistant writes
    values: tuple[Any, ...] = ()    # every value it may have (a closed list): a filter's value outside it is refused; () takes any
    state: str | None = None        # a fact of intervals: the value of the entity's row (the row of `per`) in force at the time of a row
    held: Literal["count"] | None = None     # ... of a state: how many of the entity's rows are in force then (0 for none), not a value of one
    before: bool = False            # ... of a state: the value just before that time (the plan a cancellation left)
    bins: Bins = ()     # a column or a measure in bins: the dimension's value is the lower edge of the bin it falls in (of quantiles, the number of the group)
    labels: Labels = ()             # ... of listed edges: how each bin reads
    pick: str | None = None         # of a state per a parameter: the rows in force for the request's value of that parameter
                                    # (the report currency), `per` its dimension (currency); not the row's value of `per`
    counted: bool = False           # its measure is a count (never below 0): no bin below a first edge of 0 or less
    period: Counting = "as_of"      # the rows its measure counts (the first or last value is of): every one up to as_of, those of the request's period, of its own dates
    longest: tuple[int, Within] | None = None   # a value (a session) has its rows within this time of each other: a dimension
                                    # per value of it reads only the rows that near the period (the model's promise)
    of_facts: tuple[tuple[str, str], ...] = ()     # (fact, SQL over its table): a value each fact gives its rows (the channel of
                                                   # a sale line, 'store'); no table of its own, the facts named reach it
    value_type: ValueType = "any"   # "date": its values are dates (`type: date`): a request's text value is read as one,
                                    # YYYY-MM-DD, and reaches SQL as a date
    take: Take | None = None        # the first or the last value per entity: `expr` (on `table`) of the entity's earliest
    take_fact: str = ""             # (latest) row of this fact up to as_of, the rows of one moment ordered by `ties`
    take_where: str | None = None   # only the rows of the fact that meet this condition are read ({dimension} placeholders)
    ties: tuple[tuple[str, bool], ...] = ()     # (SQL on the fact's row, descending): what orders the rows of one moment
    codes: tuple[Code, ...] = ()    # it is a column with codes of missing answers (`missing` of its table), read as empty: no value of it
    caveat: str = ""                # the author's warning, a note on every answer that reads it (caveats.py)
    reached: str = ""               # the column its table is joined on, when `expr` has a value over empty columns: read through a join, it is
                                    # empty where the join finds no row (reached.py)
    peers: Peers | None = None      # of a measure: put together over the entities most like the row's, not the entity's own value
    over: tuple[str, ...] = ()      # a dimension over dimensions: those its `expr` reads ({frequency}), no table of its own;
                                    # its value is computed on each row of a fact from theirs

    def given_by(self, fact: Fact) -> str | None:
        """What the fact gives its rows for a dimension of facts (one read by another relationship or by another of its dates: as the
        fact it is); None when it is not named."""
        given = dict(self.of_facts)
        return next((given[n] for n in (fact.name, fact.via and fact.via.of, fact.of) if n in given), None)

    def sql_on(self, fact: Fact) -> str:
        """The expression on a row of the fact: the fact's own for a dimension of facts, else `sql`."""
        assert not self.over, f"{self.name}: a dimension over dimensions is computed on a fact's rows from theirs"
        if self.of_facts:
            x = qualify(str(self.given_by(fact)), fact.table)
            return x if not self.bins else self._binned(f"({x})")
        if self.held:       # none in force: 0; a row without the entity (a value of `per`) has no such rows to count
            key = "1" if self.pick else f"({self.per_sql})" if self.per else f"{fact.table}.{fact.entity}"
            return f"CASE WHEN {key} IS NOT NULL THEN coalesce({self.sql}, 0) END"
        return self.sql_at(fact.table)

    def sql_at(self, table: str) -> str:
        """The expression on a row of `table`, the dimension's own or one its table is joined to."""
        return self.own_sql if table == self.table else self.sql

    @property
    def below(self) -> bool:
        """Whether its bins have one below the first edge (minus infinity): a first edge, unless the measure is a count
        (never below 0) binned from 0 or less."""
        first = self.first_edge
        return first is not None and not (self.counted and first <= 0)

    @property
    def first_edge(self) -> float | None:
        """The first edge its bins are written with; None without one (every multiple of a width, quantiles, no bins)."""
        match self.bins:
            case EvenBins(_, first):
                return first
            case QuantileBins() | ():
                return None
            case edges:
                return edges[0]

    @property
    def ranked(self) -> bool:
        """Whether its bins are groups by quantiles: its value is computed over every entity's, where the values are (builder/quantile_groups.py)."""
        return isinstance(self.bins, QuantileBins)

    @property
    def of_rows(self) -> bool:
        """Whether an entity without rows of its measure has no value here, not the value over no rows: it is not ranked, and adds nothing to its peers'."""
        return self.ranked or self.peers is not None

    @property
    def whole_bins(self) -> bool:
        """Whether its bins keep a whole number whole: edges (a width, its first edge) of whole numbers and no bin below."""
        return self.whole_edges and not self.below or self.ranked

    @property
    def whole_edges(self) -> bool:
        if isinstance(self.bins, QuantileBins):
            return True
        edges = (self.bins.width, *([] if self.bins.first is None else [self.bins.first])) if isinstance(self.bins, EvenBins) else self.bins
        return all(isinstance(b, int) for b in edges)

    @property
    def bin_labels(self) -> tuple[tuple[float, str], ...]:
        """(value, label) of every bin of listed edges, () without `labels`."""
        if not self.labels or not isinstance(self.bins, tuple):
            return ()
        return bin_pairs(self.bins, self.labels, self.below)

    @property
    def width_labels(self) -> WidthLabels | None:
        """How its bins of one width read; None without `labels` or with listed edges (bin_labels)."""
        return WidthLabels(self.bins.width, self.bins.first, self.labels) if isinstance(self.bins, EvenBins) and isinstance(self.labels, str) else None

    @property
    def sql(self) -> str:
        """The expression computed on the row of the dimension's table that a join found, empty where it found none: its plain
        columns are qualified by the table. A dimension from a measure reads the column of the per-entity (per-value) results joined to the fact's rows; a
        dimension of a state, the value looked up for the row's entity and time."""
        assert not self.of_facts, f"{self.name}: a dimension of facts is read on a fact's row (sql_on)"
        assert not self.over, f"{self.name}: a dimension over dimensions is computed on a fact's rows from theirs"
        if self.take:
            return f"__m_{self.name}.__v"
        if self.state:
            return f"__s_{self.name}.__v"
        if not self.measure:
            return self.found(self.own_sql)
        return self.value_of(f"__m_{self.name}.__v")

    @property
    def own_sql(self) -> str:
        """The expression on the rows of the dimension's own table; of one that has none, `sql`."""
        if self.take or self.state or self.measure:
            return self.sql
        x = qualify(self.expr, self.table)
        return self._binned(f"({x})") if self.bins else x

    def found(self, value: str) -> str:
        """A value read on the joined row of the dimension's table: empty where the join found no row."""
        return f"CASE WHEN {self.table}.{self.reached} IS NOT NULL THEN ({value}) END" if self.reached else value

    def value_of(self, v: str) -> str:
        """A dimension from a measure over `v`, the column of its measure's value in the results joined to the fact's rows
        (several dimensions per value of the same `per` share one join, each a column of it)."""
        if self.ranked:                   # the number of the group, computed with the values; a session without rows is in none
            return v
        if self.per and self.zero:        # a session without the measure's rows has 0; a row without a session, nothing
            v = f"CASE WHEN ({self.per_sql}) IS NOT NULL THEN coalesce({v}, 0) END"
        return self._binned(v)

    def _binned(self, v: str) -> str:
        """The lower edge of the bin the value v (SQL) falls in; below the first edge, minus infinity (it sorts first)."""
        def double(x: float) -> str:
            return f"CAST({float(x)!r} AS DOUBLE)"
        edge = repr if self.whole_bins else double
        near = 0.0 if self.counted and self.whole_edges else edge_near(self.bins)      # a value this little below an edge is on it; a count is a whole number

        def meets(b: float) -> str:
            return edge(b) if not near else double(b - near)
        first_edge = self.first_edge
        low = f"WHEN {v} < {meets(first_edge)} THEN CAST('-Infinity' AS DOUBLE) " if self.below and first_edge is not None else ""
        match self.bins:
            case EvenBins(width, first):
                start = f"{v} - {edge(first)}" if first is not None else v
                k = f"floor({f'(CAST({start} AS DOUBLE) + {double(near)})' if near else f'CAST({start} AS DOUBLE)'} / {edge(width)})"
                if (tens := in_tens(width, first)) is not None:         # 3 * 1 / 10, the double 0.3 a filter writes; 3 * 0.1 is 0.30000000000000004
                    at = f"({double(tens[1])} + {k} * {double(tens[0])}) / {double(tens[2])}"
                else:
                    at = f"CAST({k} AS BIGINT) * {width}" if self.whole_bins else f"{k} * {edge(width)}"
                    at = at if first is None else f"{edge(first)} + {at}"
                return f"CASE {low}ELSE {at} END" if low else at
            case QuantileBins() | ():
                return v
            case edges:
                return "CASE " + " ".join(f"WHEN {v} >= {meets(b)} THEN {edge(b)}" for b in reversed(edges)) + (f" {low.strip()}" if low else "") + " END"


NODE, DISTANCE, DEPTH, IS_LEAF = "__node", "__distance", "__depth", "__is_leaf"    # the columns a hierarchy's relation adds (hierarchy.py)
HIERARCHY_COLUMNS = frozenset((NODE, DISTANCE, DEPTH, IS_LEAF))


@dataclass(frozen=True, slots=True)
class Hierarchy:
    """A role of a table that is every node above a row's node, itself included (a person and their managers up to the
    top): from the table's `parent` column, or from a ready `closure` table of pairs (`node`, `ancestor`, maybe `distance`)."""
    table: str
    key: str
    parent: str | None = None
    closure: str | None = None
    node: str | None = None
    ancestor: str | None = None
    distance: str | None = None
    max_levels: int = 100                   # the deepest level read from a parent column: a way up that is longer, or a cycle, ends there

    @property
    def reads(self) -> tuple[str, ...]:
        """The tables of the database its rows are made from."""
        return (self.table,) if self.closure is None else (self.table, self.closure)

    def own(self, dim: Dimension) -> bool:
        """Whether a dimension on the role reads a column the hierarchy adds (a level, a distance), not one of the nodes' table."""
        return not HIERARCHY_COLUMNS.isdisjoint(columns_in(dim.expr))
