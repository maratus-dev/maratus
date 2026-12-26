"""The words of the vocabulary as names and patterns, the refusal, an instance of a base measure, the context of a reference and the scan of a formula for references
(SEMANTICS section 3)."""
from __future__ import annotations

import re
from dataclasses import dataclass

GRAINS = ("day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year", "retail_week", "retail_month", "retail_quarter", "retail_year")
UNITS = "|".join(GRAINS)
FIXED = ("day", "week", "retail_week")                       # units of a fixed number of days: no month ends to keep
UNSHIFTED = ("retail_month", "retail_quarter")              # refused in a shift and in last(n, unit)
STEP = {"life_day": 1, "life_week": 7, "life_month": 30, "life_quarter": 90,   # days of life in one step of a life dimension, or the period of the calendar one is
        "life_calendar_month": "month", "life_calendar_quarter": "quarter", "life_calendar_year": "year"}
STAGE = {f"stage_{g}": g for g in GRAINS}                   # new in the anchor's period, returning after it
LIFECYCLE = {f"lifecycle_{g}": g for g in GRAINS}           # new; returning: a row of the fact in the period before; resurrecting
PARTS = ("hour_of_day", "day_of_week", "day_of_month", "month_of_year")   # parts of a date: whole numbers of its cycles
ON_DATE = PARTS + GRAINS        # what a filter reads of a row's date: a part of it, or the calendar period it is in
CLOCKS = {"hour": 60, "minute": 1}                          # keys of the clock, finer than a day -> the minutes of one
LIFE = re.compile(r"(DAY(?=\d)|D(?=[1-9]))(0|[1-9]\d{0,3})(\+?)", re.IGNORECASE)   # D7: the first 7 days, (0, 6); DAY30+: (30, None), day 30 or later
CUT = re.compile(r"(before|after)\((\d{4}-\d{2}-\d{2}|(?:last(?: [1-9]\d{0,3})?|this) (?:(?:fiscal|retail)[ _])?(?:day|week|month|quarter|year)s?)\)", re.IGNORECASE)
ANCHOR = re.compile(r"anchor\(([A-Za-z_]\w*)\)", re.IGNORECASE)
EACH = re.compile(r"each\(([A-Za-z_]\w*)\)", re.IGNORECASE)     # @each(measure): a window around each row the count measure counts
SHIFT = re.compile(rf"shift\((-?[1-9]\d{{0,3}}),\s*({UNITS})\)", re.IGNORECASE)
PERIOD_SHIFT = re.compile(r"shift\((-?[1-9]\d{0,3}),\s*period\)", re.IGNORECASE)   # n periods as long as the request's `period`
PARALLEL = re.compile(rf"parallel\((-?[1-9]\d{{0,3}}),\s*({UNITS})\)", re.IGNORECASE)   # the whole periods a row's days move to
PER_OWN = "__own_"                                           # ... the period of a row's date before the shift of the nested measure
PER_GRAIN = "__per_"                                           # + a period: a key of an inner answer (Evaluator.nest_values)
COMPARE = ("delta", "relative_change")                                  # after a shift: the measure minus itself shifted, and that over it
NAMED_COMPARE = re.compile(rf"(delta|relative_change)\((-?[1-9]\d{{0,3}}),\s*({UNITS}|period)\)", re.IGNORECASE)
SHARE_ARGS = re.compile(r"share\((.*)\)", re.IGNORECASE | re.DOTALL)
LIFE_RANGE = re.compile(r"life\((0|-?[1-9]\d{0,3}),\s*(0|-?[1-9]\d{0,3})(,\s*hour)?\)", re.IGNORECASE)   # days below 0: before the anchor day
PLACEHOLDER = re.compile(r"\{([A-Za-z_]\w*)\}")
SCOPE = re.compile(r"(total|by|ignore)(?:\(([^)]*)\))?", re.IGNORECASE)
LAST = re.compile(rf"last\(([1-9]\d{{0,3}}),\s*({UNITS})\)", re.IGNORECASE)
TO_DATE = re.compile(rf"to_date(?:\(({UNITS.removeprefix('day|')})\))?", re.IGNORECASE)
STATES = ("closing", "opening", "touching", "average", "each_day", "duration")          # a measure of an interval fact read on the days of a row


def life_of(m: re.Match) -> tuple[int, int | None]:
    """The first and the last day of life (days since the anchor) of D<n>, DAY<n> or DAY<n>+ (LIFE)."""
    n = int(m[2])
    return (0, n - 1) if m[1].upper() == "D" else (n, None if m[3] else n)


def day_reached(life: tuple) -> int:
    """The day of life a cohort has reached to be counted in a life window: its last day, the first of an open one; a
    window that ends before the anchor day has been lived once the anchor is known (day 0, the anchor's own)."""
    return max(life[1] if life[1] is not None else life[0], 0)


class Refused(Exception):
    """The request is refused (SEMANTICS.md, section 8)."""


def _named_compare(mod: str) -> tuple[str, int, str] | None:
    """(delta | relative_change, n, unit) of delta(n, unit) / relative_change(n, unit), None for another modifier."""
    m = NAMED_COMPARE.fullmatch(mod)
    return (m[1].lower(), int(m[2]), m[3].lower()) if m else None


def _share_arg(mod: str) -> str | None:
    """What share(...) names, a modifier or dimensions; None for another modifier; refused when it names nothing."""
    m = SHARE_ARGS.fullmatch(mod)
    if m is None:
        return None
    arg = m[1].strip()
    if not arg or "@" in arg:
        raise Refused("share names one modifier or dimensions")
    return arg


def _comparison(mod: str) -> bool:
    """A modifier that shares or compares this measure with another context: share(X), delta(n, unit), relative_change(n, unit). Without the
    brackets, which say what it compares with, the word is one all the same: such a reference is refused."""
    return mod.lower() in (*COMPARE, "share") or _named_compare(mod) is not None or SHARE_ARGS.fullmatch(mod) is not None


@dataclass(frozen=True)
class Inst:
    measure: str
    filters: frozenset[str]
    life: tuple[int, int] | None             # (first, last) day of life
    trim: tuple[str, Inst] | None            # (modifier, ranking instance)
    shift: tuple[int, str] | None = None     # (n, unit): the rows' dates are moved by -n units
    whole: frozenset[str] | None = None      # @total: breakdown dimensions dropped; None: none; an empty set never
    every: bool = False                      # @total without arguments: the whole breakdown dropped
    ignore: frozenset[str] = frozenset()     # @ignore: request filters on these dimensions do not apply
    per: tuple[str, str, str] | None = None  # nested: (nested measure, its agg, "entity" or a dimension)
    window: tuple | None = None              # ("last", n, unit) | ("to_date", unit | None)
    keep: frozenset[str] | None = None       # @by: the only breakdown dimensions kept; None: no such limit
    cut: tuple | None = None                 # @before, @after: (first day kept | None, last day kept | None)
    anchor: str | None = None                # @anchor(name): counted in an inner answer under that anchor
    parallel: bool = False                   # the shift reads the whole periods of its unit the row's days move to
    version: str | None = None               # @version(first | previous | last): the publication of each record it reads
    pool: Inst | None = None                 # ranking a comparison's trim: the other side's ranking, one threshold for both


@dataclass(frozen=True)
class Ctx:
    filters: frozenset[str] = frozenset()
    life: tuple[int, int] | None = None
    trim: tuple[str, Inst] | None = None
    shift: tuple[int, str] | None = None
    whole: frozenset[str] | None = None
    every: bool = False
    ignore: frozenset[str] = frozenset()
    window: tuple | None = None
    keep: frozenset[str] | None = None
    cut: tuple | None = None
    anchor: str | None = None
    parallel: bool = False
    version: str | None = None


def scan_refs(text: str, measures) -> list[tuple[int, int, str, list[str]]]:
    """Measure references in a formula: (start, end, name, modifiers), skipping quoted strings and identifiers."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n and not (text[j] == c and (j + 1 >= n or text[j + 1] != c)):
                j += 2 if text[j] == c else 1
            i = j + 1
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            name, mods = text[i:j], []
            if j < n and text[j] == ".":                           # a funnel's step: funnel.step
                k = j + 1
                while k < n and (text[k].isalnum() or text[k] == "_"):
                    k += 1
                if text[i:k] in measures:
                    name, j = text[i:k], k
            while j < n and text[j] == "@":
                k = j + 1
                while k < n and (text[k].isalnum() or text[k] == "_"):
                    k += 1
                mod = text[j + 1:k]
                if k < n and text[k] == "(":                     # arguments, nested too: life(7, 13), share(shift(-1, month))
                    depth, close = 1, k + 1
                    while close < n and depth:
                        if text[close] == "(":
                            depth += 1
                        elif text[close] == ")":
                            depth -= 1
                        close += 1
                    if depth:
                        raise Refused("a modifier's arguments are not closed")
                    inner = re.sub(r"\s*([(),])\s*", r"\1", re.sub(r"\s+", " ", text[k + 1:close - 1])).strip()       # one space between words: before(this month)
                    mod += "(" + re.sub(r",", ", ", inner) + ")"
                    k = close
                elif k < n and text[k] == "+" and LIFE.fullmatch(mod) and (k + 1 == n or text[k + 1] in " @),"):
                    mod, k = mod + "+", k + 1                   # DAY29+, not a plus between two operands
                mods.append(mod)
                j = k
            prev = text[i - 1] if i else ""
            if name in measures and prev != ".":
                out.append((i, j, name, mods))
            i = j
            continue
        i += 1
    return out
