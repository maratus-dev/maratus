"""Long decimal numbers in a product: DuckDB multiplies two decimals in 18 digits when each has no more, so
`100.0 * 1.6448536269514722` overflows. Such a number is written with an exponent (`...e0`), a double on every database.
Short numbers (0.21, 1.2, 100.0) stay as written."""
from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import TokenType

LONG = 12       # the digits the decimal numbers of one product may have together


def _factors(node: exp.Expr) -> list[exp.Expr]:
    """What a product multiplies, through parentheses, signs and the products inside it."""
    match node:
        case exp.Mul():
            return [*_factors(node.this), *_factors(node.expression)]
        case exp.Paren() | exp.Neg():
            return _factors(node.this)
        case _:
            return [node]


def _numbers(node: exp.Expr) -> list[exp.Literal]:
    return [x for x in _factors(node) if isinstance(x, exp.Literal) and not x.is_string and "e" not in x.this.lower()]


def _long(tree: exp.Expr) -> list[exp.Literal]:
    """The decimal literals of the products whose literals have more than LONG digits together."""
    out: list[exp.Literal] = []
    for mul in tree.find_all(exp.Mul):
        numbers = _numbers(mul)
        if any("." in x.this for x in numbers) and sum(len(x.this.replace(".", "").lstrip("0")) for x in numbers) > LONG:
            out += [x for x in numbers if "." in x.this]
    return out


def widen(tree: exp.Expr) -> exp.Expr:
    """`tree` with the long numbers of its products written as doubles (changed in place)."""
    for x in _long(tree):
        if not x.this.lower().endswith("e0"):
            x.set("this", f"{x.this}e0")
    return tree


def widened(text: str) -> str:
    """The same for an expression kept as text (a model's `expr`): its other characters stay as written. A text the
    parser cannot read is returned as it is; whoever reads it says what is wrong."""
    if "*" not in text or "." not in text:
        return text
    try:
        long = {x.this for x in _long(sqlglot.parse_one(text, read="duckdb"))}
        tokens = sqlglot.Dialect.get_or_raise("duckdb").tokenize(text) if long else []
    except (SqlglotError, RecursionError):
        return text
    for t in reversed(tokens):
        if t.token_type == TokenType.NUMBER and t.text in long:
            text = f"{text[:t.end + 1]}e0{text[t.end + 1:]}"
    return text
