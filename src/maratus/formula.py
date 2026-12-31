"""SQL written in the model, read by an SQL tokenizer and parser (sqlglot), never by text search.

Two kinds of text are written in a model, both in DuckDB's SQL:

- a derived measure's formula: SQL over other measures, each named as `NAME` or `NAME@modifier@...`
  (the modifiers written right after the name, without spaces);
- a condition (`where` of a measure or a modifier): SQL over the fact's columns, with `{dimension}` placeholders.

Quoted strings, quoted identifiers, qualified columns (`t.revenue`) and function names (`count(...)`) are never
references. A formula is parsed once; the compiler then builds the answer's expressions as syntax trees.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.tokenizer_core import Token, TokenType

from .decimals import widen
from .domain import DOMAIN, in_domain
from .expressions import parsed, quote_hint
from .walks import find, rewritten
from .whole_numbers import MOST, TO_WHOLE, places_written, to_whole

READ = "duckdb"                     # the dialect formulas and conditions are written in
REF = "__ref"                       # placeholder columns standing for measure references in a parsed formula
ALL_LEVELS = "all_levels"           # the last argument of rank(x, ..., all_levels): ranked among the rows of every level
ALL_ROWS = "all"                    # rank(x, all), shrunk(x, n, all): over every row of the answer (DAX's RANK without PARTITIONBY)
AS_OF = "as_of"                     # {as_of} in a condition: the request's as_of, a date (no dimension takes the name)
CALLS = ("running", "first", "previous", "next",    # calculations over the answer that take keys of `by` after x, as rank does
         "forecast", "forecast_low", "forecast_high", "backtest_mae", "backtest_mase", "backtest_mape", "zscore", "anomaly",   # ... or a word (a method)
         "expected", "expected_low", "expected_high", "projected", "projected_low", "projected_high",
         "shrunk")                                       # ... after x and n
ELAPSED = "elapsed"                 # elapsed(month), elapsed(x, month): the share of the row's month gone by as_of (evenly, by x's profile)
LIVED = "lived"                     # lived(x, w): the share of the row's cohort, counted by w, that lived x's life window
# built-in modifiers lived refuses on x: it reads only the life windows of x (a filter modifier of the model is not one)
NON_WINDOW = ("shift", "parallel", "anchor", "each", "before", "after", "same_entities", "version", "delta", "relative_change", "share", "total", "by", "ignore",
              "last", "to_date")
# periods a year holds of each calendar key a profile reads (`elapsed(x, month)`: x a year back, 12 months; a day is gone or not)
PER_YEAR = {"week": 52, "month": 12, "quarter": 4, "year": 1, "fiscal_quarter": 4, "fiscal_year": 1, "retail_week": 52, "retail_year": 1}
WORDS = (ALL_LEVELS, ALL_ROWS, "moving", "smooth", "holt", "winters", "winters_mul", "linear", "naive", "drift", "snaive", "linear_season", "log_linear",
         "theta", "croston", "croston_sba", "damped", "auto", "smoothing", "folds", "season", "mad", "above", "below", "tail")
#        plain names in those calls that are words, not keys of `by`


class FormulaError(ValueError):
    """The text is not valid SQL, or names something the model does not have."""


@dataclass(frozen=True, slots=True)
class Ref:
    name: str
    mods: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Formula:
    tree: exp.Expr            # the formula with every reference replaced by the column __ref<j>
    refs: tuple[Ref, ...]           # reference j
    columns: tuple[str, ...]        # other plain names in the formula (none in a valid derived measure)
    keys: tuple[str, ...] = ()      # keys of `by` a calculation over the answer goes within: rank(x, category), running(x, category)


def _tokens(text: str) -> list[Token]:
    try:
        return sqlglot.Dialect.get_or_raise(READ).tokenize(text)
    except TokenError as e:
        raise FormulaError(f"cannot read {text!r}: {e}") from e


QUOTED = frozenset(t for t in TokenType if t.name.endswith("_STRING") or t in (TokenType.STRING, TokenType.IDENTIFIER))    # 'x', "x", E'x', $$x$$ ...
OPENS, CLOSES = (TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE, TokenType.CASE), (TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE, TokenType.END)


def shape(text: str) -> tuple[int, int]:
    """(tokens, nesting) of a text: how many tokens it has, and how deep its parentheses and CASE ... END go, read
    without the parser (which recurses some twenty frames a level, past Python's limit at 45 levels)."""
    toks, depth, deepest = _tokens(text), 0, 0
    for t in toks:
        depth += t.token_type in OPENS
        depth -= t.token_type in CLOSES
        deepest = max(deepest, depth)
    return len(toks), deepest


def _next_to(a: Token, b: Token) -> bool:
    return b.start == a.end + 1


def is_name(text: str) -> bool:
    """Is the text a single plain name for the tokenizer (so that it can be found in a formula)?"""
    try:
        toks = _tokens(text)
    except FormulaError:
        return False
    return len(toks) == 1 and toks[0].token_type == TokenType.VAR and toks[0].text == text


def _refs(text: str, names: frozenset[str]) -> list[tuple[int, int, Ref]]:
    """(start, end inclusive, reference) for every measure reference in the text."""
    toks, out, i = _tokens(text), [], 0
    while i < len(toks):
        t = toks[i]
        prev, nxt = (toks[i - 1] if i else None), (toks[i + 1] if i + 1 < len(toks) else None)
        qualified = prev is not None and prev.token_type == TokenType.DOT and _next_to(prev, t)
        name, last = t.text, i
        if (i + 2 < len(toks) and nxt is not None and nxt.token_type == TokenType.DOT and _next_to(t, nxt) and _next_to(nxt, toks[i + 2])
                and toks[i + 2].token_type == TokenType.VAR and f"{t.text}.{toks[i + 2].text}" in names):
            name, last = f"{t.text}.{toks[i + 2].text}", i + 2          # a funnel's step: funnel.step
            nxt = toks[i + 3] if i + 3 < len(toks) else None
        call = nxt is not None and nxt.token_type == TokenType.L_PAREN
        if t.token_type != TokenType.VAR or name not in names or qualified or call:
            i += 1
            continue
        mods, end, j = [], toks[last].end, last + 1
        while j + 1 < len(toks) and toks[j].text == "@" and toks[j].start == end + 1 and _next_to(toks[j], toks[j + 1]):
            k, mod = j + 1, ""
            while k < len(toks) and toks[k].token_type in (TokenType.VAR, TokenType.NUMBER) and (k == j + 1 or _next_to(toks[k - 1], toks[k])):
                mod += toks[k].text
                k += 1
            if not mod:
                break
            if k < len(toks) and toks[k].token_type == TokenType.L_PAREN and _next_to(toks[k - 1], toks[k]):
                depth, inner, k = 1, [], k + 1     # arguments, nested too: life(7, 13), shift(-1, month), share(shift(-1, month))
                while k < len(toks):
                    tok = toks[k]
                    if tok.token_type in QUOTED:     # its text would be read without the quotes: before('2026-01-01')
                        raise FormulaError(f"{t.text}@{mod}(...): a modifier's arguments are names and numbers, not quoted text ({tok.text!r})")
                    if tok.token_type == TokenType.L_PAREN:
                        depth += 1
                    elif tok.token_type == TokenType.R_PAREN:
                        depth -= 1
                        if depth == 0:
                            break
                    inner.append(tok)
                    k += 1
                if depth:
                    raise FormulaError(f"{t.text}@{mod}(: the modifier's arguments are not closed")
                mod = f"{mod}({_arguments(text, inner)})"
                k += 1
            elif (k < len(toks) and toks[k].text == "+" and _next_to(toks[k - 1], toks[k]) and re.fullmatch(r"(?:D|DAY)\d+", mod, re.IGNORECASE)
                  and (k + 1 == len(toks) or not _next_to(toks[k], toks[k + 1]) or toks[k + 1].text in ("@", ")", ","))):
                mod, k = mod + "+", k + 1          # DAY30+: day 30 or later; a plus that touches the next operand adds it
            mods.append(mod)
            end, j = toks[k - 1].end, k
        out.append((t.start, end, Ref(name, tuple(mods))))
        i = j
    return out


def _arguments(text: str, inner: list[Token]) -> str:
    """A modifier's arguments from their tokens: a comma with its space; two words or numbers written apart stay apart
    (before(last 3 months)), everything else is joined."""
    out = ""
    for tok in inner:
        part = ", " if tok.token_type == TokenType.COMMA else text[tok.start:tok.end + 1]
        if out and out[-1].isalnum() and part[0].isalnum() and text[tok.start - 1].isspace():
            out += " "
        out += part
    return out


def _all_named(text: str) -> str:
    """The text with the word `all` as an argument after the first (`rank(x, all)`) written as a name: the parser reads
    a bare ALL there as SQL's ALL and drops it, so that `rank(x, all)` was `rank(x)`, silently."""
    toks = _tokens(text)
    for before, tok, after in reversed(list(zip(toks, toks[1:], toks[2:]))):
        if tok.token_type == TokenType.ALL and before.token_type == TokenType.COMMA and after.token_type in (TokenType.COMMA, TokenType.R_PAREN):
            text = f'{text[:tok.start]}"{ALL_ROWS}"{text[tok.end + 1:]}'
    return text


def _parse(text: str, formula: bool = False) -> exp.Expr:
    try:
        tree = parsed(text, formula)
    except ParseError as e:
        raise FormulaError(f"not valid SQL: {text!r}{quote_hint(text)}") from e
    except RecursionError as e:        # a chain of unary minus signs or NOTs nests without parentheses
        raise FormulaError(f"nested too deep to read: {text[:80]!r}...") from e
    if tree is None:
        raise FormulaError(f"empty formula: {text!r}")
    return tree


@lru_cache(maxsize=4096)
def parse_reference(text: str, names: frozenset[str]) -> Ref | None:
    """A whole text that is one measure reference (a request's `measures` entry), or None."""
    found = _refs(text.strip(), names)
    if len(found) != 1:
        return None
    start, end, ref = found[0]
    return ref if (start, end) == (0, len(text.strip()) - 1) else None


@lru_cache(maxsize=4096)
def parse_formula(text: str, names: frozenset[str]) -> Formula:
    """A derived measure's formula: its references to measures and the SQL around them."""
    found = _refs(text, names)
    pieces, last = [], 0
    for j, (start, end, _) in enumerate(found):
        pieces += [text[last:start], f"{REF}{j}"]
        last = end + 1
    tree = _parse(_all_named("".join([*pieces, text[last:]])), formula=True)
    if any(places_written(node) is None for node in find(tree, *TO_WHOLE)):
        raise FormulaError(f"round(x, n), trunc(x, n): n is a whole number from -{MOST} to {MOST}, written as such: round(x, 2), round(x, -3) to thousands; "
                           f"not so in {text!r}")
    refs = [ref for _, _, ref in found]
    tree = widen(_profiles(tree, refs))
    tree = _shares(tree, refs)
    keys = [c for c in within_keys(tree) if not c.name.startswith(REF)]
    named = {id(c) for c in keys}           # by identity: the same name elsewhere in the formula is still a column
    columns = tuple(dict.fromkeys(c.name for c in tree.find_all(exp.Column) if (not c.name.startswith(REF) or c.table) and id(c) not in named))
    return Formula(tree, tuple(refs), columns, tuple(dict.fromkeys(c.name for c in keys if c.name not in WORDS)))


def _profiles(tree: exp.Expr, refs: list[Ref]) -> exp.Expr:
    """elapsed(x, key): x's profile a year back, read twice: over the days of the row gone by as_of (x shifted a year
    back in units of the key: `x@shift(-12, month)`, which reads no day moved past as_of) and over the whole period of the
    row (`x@parallel(-12, month)`): `elapsed(x@shift(...), x@parallel(...), key)`, the references added to `refs`. A
    modifier on x goes down to its measures. A key without a profile (day, a retail month) is left as written: refused
    when compiled, with the reason."""
    def put(node: exp.Expr) -> exp.Expr:
        if not (isinstance(node, exp.Anonymous) and node.name.lower() == ELAPSED and len(node.expressions) == 2):
            return node
        x: exp.Expr = node.expressions[0]
        key = node.expressions[1]
        if not (isinstance(key, exp.Column) and not key.table and key.name in PER_YEAR):
            return node

        def read(word: str) -> exp.Expr:
            def moved(c: exp.Expr) -> exp.Expr:
                if isinstance(c, exp.Column) and not c.table and c.name.startswith(REF):
                    r = refs[int(c.name[len(REF):])]
                    refs.append(Ref(r.name, (*r.mods, f"{word}({-PER_YEAR[key.name]}, {key.name})")))
                    return exp.column(f"{REF}{len(refs) - 1}")
                return c
            return x.copy().transform(moved)
        return exp.Anonymous(this=node.this, expressions=[read("shift"), read("parallel"), key.copy()])
    given = len(refs)
    tree = tree.transform(put)
    if len(refs) == given:
        return tree
    return _compact(tree, refs)                 # x as written inside elapsed(...) is read no more: its references go


def _compact(tree: exp.Expr, refs: list[Ref]) -> exp.Expr:
    """The references the tree still reads, in order of first use, renumbered: those of an expression a word rewrote away go."""
    used = list(dict.fromkeys(int(c.name[len(REF):]) for c in tree.find_all(exp.Column) if not c.table and c.name.startswith(REF)))
    refs[:] = [refs[j] for j in used]
    new = {j: k for k, j in enumerate(used)}

    def number(c: exp.Expr) -> exp.Expr:
        if isinstance(c, exp.Column) and not c.table and c.name.startswith(REF):
            return exp.column(f"{REF}{new[int(c.name[len(REF):])]}")
        return c
    return tree.transform(number)


def _shares(tree: exp.Expr, refs: list[Ref]) -> exp.Expr:
    """lived(x, w): the share of the row's cohort that lived the life window of x, counted by w
    (docs/design/cohort-triangle.md). w is read twice: with the window of x (the longest one x's references name, the one
    complete(x) waits for last) over without life windows, so `lived(arpu@D30, new_customers)` is written out as
    `new_customers@D30 / nullif(new_customers, 0)`, the formula it replaces. Only the life windows of x are read: its
    other modifiers are not (a shift, a window over dates, an anchor or a comparison on x is refused; a filter modifier
    of x is not w's)."""
    from .model.refs import life_window, lived  # imported here: the model package reads this module

    def window_of(mod: str) -> tuple[int, str] | None:
        """(days the cohort must have lived, the modifier as written) of a life-window modifier, None for another."""
        try:
            win = life_window(mod)
        except ValueError:
            return None
        return None if win is None else (lived(win), mod)

    def refs_in(node: exp.Expr) -> list[exp.Column]:
        return [c for c in node.find_all(exp.Column) if not c.table and c.name.startswith(REF)]

    def changed(ref: Ref, win: str | None) -> Ref:
        """The reference with its life windows dropped and `win` where the first of them stood (last, when it had none)."""
        mods: list[str] = []
        for m in ref.mods:
            if window_of(m) is not None:
                if win is not None:
                    mods.append(win)
                    win = None
                continue
            mods.append(m)
        if win is not None:
            mods.append(win)
        return Ref(ref.name, tuple(mods))

    def put(node: exp.Expr) -> exp.Expr:
        if not (isinstance(node, exp.Anonymous) and node.name.lower() == LIVED):
            return node
        if len(node.expressions) != 2:
            raise FormulaError("lived(...): expected lived(x, w): the measure x whose life window is read, and the measure w that counts "
                               "the cohort, e.g. lived(arpu@D30, new_customers)")
        x, w = node.expressions[0], node.expressions[1].transform(put)       # a lived(...) inside w is read first
        found: list[tuple[int, str]] = []
        for c in refs_in(x):
            r = refs[int(c.name[len(REF):])]
            for m in r.mods:
                if (got := window_of(m)) is not None:
                    found.append(got)
                elif m.split("(")[0].lower() in NON_WINDOW:
                    raise FormulaError(f"lived(x, w): x = {r.name}@{m} carries a modifier of its own; lived reads only the life windows "
                                       f"of x (write e.g. lived(arpu@D30, new_customers))")
        if not found:
            raise FormulaError("lived(x, w): x names no measure with a life window; write e.g. lived(arpu@D30, new_customers): the share "
                               "of the cohort counted by w that has lived the window of x by as_of")
        if not refs_in(w):
            raise FormulaError("lived(x, w): w names no measure; w counts the cohort whose share lived the window (new_customers)")
        win = max(found)[1]
        sides: list[exp.Expr] = []
        for ws in (win, None):              # w with the window of x, then without life windows
            made: dict[int, exp.Expr] = {}

            def swap(c: exp.Expr, ws: str | None = ws, made: dict[int, exp.Expr] = made) -> exp.Expr:
                if isinstance(c, exp.Column) and not c.table and c.name.startswith(REF):
                    j = int(c.name[len(REF):])
                    if j not in made:
                        refs.append(changed(refs[j], ws))
                        made[j] = exp.column(f"{REF}{len(refs) - 1}")
                    return made[j].copy()
                return c
            sides.append(w.transform(swap))
        return exp.Div(this=sides[0], expression=sides[1])     # safe() makes the divisor nullif(..., 0) at build
    given = len(refs)
    tree = tree.transform(put)
    return tree if len(refs) == given else _compact(tree, refs)


def within_keys(tree: exp.Expr) -> list[exp.Column]:
    """The plain names after the first argument of a calculation over the answer (`rank(margin, category)`,
    `running(revenue, category)`, `rank(x, all)`): the keys of `by` it goes within, and the words all and all_levels."""
    out = []
    for node in tree.walk():
        if isinstance(node, exp.Anonymous) and node.name.lower() == ELAPSED:     # elapsed(month), elapsed(x, month): the key last
            out += [c for c in node.expressions[-1:] if isinstance(c, exp.Column) and not c.table and not c.name.startswith(REF)]
        elif isinstance(node, exp.Rank) or (isinstance(node, exp.Anonymous) and node.name.lower() in CALLS):
            after = node.expressions[2:] if isinstance(node, exp.Anonymous) and node.name.lower() == "shrunk" else node.expressions[1:]
            out += [c for c in after if isinstance(c, exp.Column) and not c.table]
        elif isinstance(node, exp.First) and isinstance(key := node.args.get("expression"), exp.Column) and not key.table:
            out.append(key)
    return out


DIVISIONS = (exp.Div, exp.IntDiv, exp.Mod)     # a / b, a // b, a % b: empty where b is 0 or empty (safe())


def _zero(e: exp.Expr) -> bool:
    return isinstance(e, exp.Literal) and not e.is_string and float(e.this) == 0


def _guarded(divisor: exp.Expr) -> bool:
    """A divisor that cannot be 0: a number other than 0, or nullif(x, 0) already."""
    d = divisor.unnest()
    if isinstance(d, exp.Neg):
        d = d.this.unnest()
    if isinstance(d, exp.Literal) and not d.is_string:
        return not _zero(d)
    return isinstance(d, exp.Nullif) and _zero(d.expression.unnest())


def safe(node: exp.Expr) -> exp.Expr:
    """A division of a formula as DAX's DIVIDE and MetricFlow's ratio metrics write it: `a / b` is `a / nullif(b, 0)`,
    empty where b is 0 or empty, on every database (DuckDB would give inf or NaN, PostgreSQL, SQL Server and Oracle an
    error, ClickHouse inf). The same for `//` and `%`. A divisor that is a number other than 0, or nullif(x, 0)
    already, is left as written. power, sqrt, ln and exp outside their domain are empty too (domain.py)."""
    if isinstance(node, DOMAIN):
        return in_domain(node)
    if isinstance(node, DIVISIONS) and not _guarded(node.expression):
        divisor = node.expression.unnest()
        node.set("expression", exp.Nullif(this=divisor.copy(), expression=exp.Literal.number(0)))
    return node


def build(formula: Formula, parts: list[exp.Expr]) -> exp.Expr:
    """The formula with reference j replaced by parts[j], each in parentheses, its divisions and domains safe (safe()), its round, floor, ceil and
    trunc told as a measure's `round` is (whole_numbers.py)."""
    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table and node.name.startswith(REF):
            part = parts[int(node.name[len(REF):])]
            return part.copy() if isinstance(part, (exp.Column, exp.Paren)) else exp.Paren(this=part.copy())
        return node
    tree = rewritten(formula.tree.copy(), to_whole, *TO_WHOLE)       # first: the domain of power writes a floor of its own
    return exp.Paren(this=rewritten(rewritten(tree, safe, *DIVISIONS, *DOMAIN), put, exp.Column))


@lru_cache(maxsize=4096)
def qualify(expr: str, table: str) -> str:
    """An expression over one table, with every plain column name qualified by the table."""
    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table:
            return exp.column(node.this.copy(), table=exp.to_identifier(table))
        return node
    return _parse(expr).transform(put).sql(dialect=READ)


def requalify(expr: str, table: str, other: str) -> str:
    """An expression over one table read on another (a role of it): every column is qualified by `other`, plain ones and
    those qualified by `table`."""
    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.table in ("", table):
            return exp.column(node.this.copy(), table=exp.to_identifier(other))
        return node
    return _parse(expr).transform(put).sql(dialect=READ)


@lru_cache(maxsize=4096)
def columns_in(text: str) -> tuple[str, ...]:
    """Plain column names an SQL expression reads, in order of first use."""
    return tuple(dict.fromkeys(c.name for c in _parse(text).find_all(exp.Column) if c.name))


@lru_cache(maxsize=4096)
def tables_in(text: str) -> tuple[str, ...]:
    """Table names that qualify columns in an SQL expression (`users` in `users.first_seen`)."""
    return tuple(dict.fromkeys(c.table for c in _parse(text).find_all(exp.Column) if c.table))


def field_of(text: str, qualifier: str, table: str | None) -> tuple[str, ...]:
    """`v.plan` where `v` is no table but a column with fields: (v, plan), the column and the path to its field; `t.v.plan` over the table t is the same."""
    parts = next(([p.name for p in c.parts] for c in _parse(text).find_all(exp.Column) if c.table == qualifier), [])
    return tuple(parts[1:] if len(parts) > 2 and parts[0] == table else parts)


@lru_cache(maxsize=4096)
def placeholders(text: str) -> tuple[tuple[int, int, str], ...]:
    """(start, end inclusive, dimension) for every {dimension} placeholder in a condition."""
    toks, out = _tokens(text), []
    for a, b, c in zip(toks, toks[1:], toks[2:]):
        if a.token_type == TokenType.L_BRACE and b.token_type == TokenType.VAR and c.token_type == TokenType.R_BRACE \
                and _next_to(a, b) and _next_to(b, c):
            out.append((a.start, c.end, b.text))
    return tuple(out)


def dimensions_of(text: str | None) -> tuple[str, ...]:
    """The dimensions a condition refers to, in order of first use ({as_of} is the request's day, not a dimension)."""
    return tuple(dict.fromkeys(d for _, _, d in placeholders(text) if d != AS_OF)) if text else ()


def reads_as_of(text: str | None) -> bool:
    """Does the text name {as_of}, the request's as_of?"""
    return bool(text) and any(d == AS_OF for _, _, d in placeholders(str(text)))


def at_as_of(text: str, day: str) -> str:
    """The text with every {as_of} replaced by the date literal `day` (DuckDB's SQL, as the model's)."""
    pieces, last = [], 0
    for start, end, d in placeholders(text):
        if d == AS_OF:
            pieces += [text[last:start], f"DATE '{day}'"]
            last = end + 1
    return "".join([*pieces, text[last:]])


def fill(text: str, column: Callable[[str], str]) -> str:
    """The condition with every {dimension} replaced by column(dimension), checked to be valid SQL."""
    pieces, last = [], 0
    for start, end, d in placeholders(text):
        pieces += [text[last:start], column(d)]
        last = end + 1
    out = "".join([*pieces, text[last:]])
    _parse(out)
    return out


def fill_tables(text: str, rel: Callable[[str], str]) -> str:
    """A query written by hand with every {table} replaced by rel(table); not parsed (that is check_query)."""
    pieces, last = [], 0
    for start, end, t in placeholders(text):
        pieces += [text[last:start], rel(t)]
        last = end + 1
    return "".join([*pieces, text[last:]])


def check_query(text: str) -> None:
    """A whole query (SELECT or WITH ... SELECT) in DuckDB's SQL."""
    try:
        trees = sqlglot.parse(text, read=READ)
    except (ParseError, TokenError) as e:
        raise FormulaError(f"not valid SQL: {(str(e).splitlines() or [''])[0]}") from e
    if len(trees) != 1 or not isinstance(trees[0], exp.Query):
        raise FormulaError("expected one SELECT statement")


@lru_cache(maxsize=4096)
def check_condition(text: str) -> None:
    """Refuse a condition that is not valid SQL (placeholders read as plain columns), or an `every` that is not one
    condition of its own (SEMANTICS section 2: `every(c)`)."""
    out = fill(text, lambda d: f'"__d_{d}"')
    calls = [a for a in _parse(out).find_all(exp.Anonymous) if str(a.this).lower() == "every"]
    if any(len(a.expressions) != 1 or any(b is not a and b in calls for b in a.walk()) for a in calls):
        raise FormulaError("every takes one condition, without an every inside it")
