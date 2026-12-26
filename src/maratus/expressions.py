"""The model's SQL read as an expression, never as a statement. sqlglot reads a text that begins with a word some statement begins with as that statement:
a column named `call`, `comment`, `load`, `update` or `set` became a command, whose columns nobody saw and which died in the database. An expression
begins no statement, and one word alone is a column, unless it is a value (`true`) or a function without brackets (`current_date`)."""
from __future__ import annotations

import re
from typing import Any, ClassVar

import sqlglot
from sqlglot import exp
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.errors import ParseError
from sqlglot.tokenizer_core import TokenType

WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
VALUES = frozenset({"true", "false", "null", "current_date", "current_time", "current_timestamp", "localtime", "localtimestamp", "current_user", "session_user", "current_catalog",
                    "current_schema", "current_role"})
RESERVED = frozenset(DuckDB.Generator.RESERVED_KEYWORDS)       # DuckDB's own: such a word names a column in quotes only
OPERATORS = frozenset({"and", "or", "not", "in", "is", "as", "case", "when", "then", "else", "end", "like", "ilike", "cast", "try_cast", "distinct", "null", "true", "false"})
NAMES = (RESERVED - OPERATORS) | {"between", "if", "map", "regexp", "rlike", "xor", "uncache", "alter", "drop", "force", "insert", "install", "revoke",
                                "rollback", "partitioned_by"}      # words that may be meant for a column's name
STATEMENT = re.compile(r"\s*(analyze|analyse|create|desc|describe|grant|pivot|pivot_longer|pivot_wider|show|summarize|unpivot)\b(?!\s*\()", re.IGNORECASE)      # DuckDB reads a statement


class Expressions(DuckDB):
    """DuckDB's SQL in which no word begins a statement."""
    class Tokenizer(DuckDB.Tokenizer):
        COMMANDS: ClassVar[set[TokenType]] = set()

    class Parser(DuckDB.Parser):  # type: ignore[misc, valid-type]  # sqlglot declares a dialect's Parser as an attribute; its dialects extend it so
        STATEMENT_PARSERS: ClassVar[dict[TokenType, Any]] = {k: v for k, v in DuckDB.Parser.STATEMENT_PARSERS.items() if k is TokenType.SEMICOLON}


class Formulas(Expressions):
    """The same, in which first(...) is any call: a formula's first(x, key, ...) takes keys of `by` (SQL's first takes two)."""
    class Parser(Expressions.Parser):
        FUNCTIONS: ClassVar[dict[str, Any]] = {k: v for k, v in DuckDB.Parser.FUNCTIONS.items() if k != "FIRST"}


def parsed(text: str, formula: bool = False) -> exp.Expr:
    """The expression as a tree; sqlglot's ParseError for a text that is none (a column named by a reserved word without its quotes)."""
    word = text.strip()
    if STATEMENT.match(text) is not None:
        raise ParseError(f"no expression: {text}")
    try:
        tree: exp.Expr | None = sqlglot.parse_one(text, read=Formulas if formula else Expressions)
    except ParseError:
        if WORD.fullmatch(word) is None:
            raise
        tree = None
    if WORD.fullmatch(word) is not None and word.lower() not in VALUES and not isinstance(tree, exp.Column):
        if word.lower() in RESERVED:
            raise ParseError(f"{word} is a word of SQL")
        return exp.column(exp.to_identifier(word, quoted=True))
    if tree is None or tree.find(exp.Command) is not None:      # `if > 1`
        raise ParseError(f"no expression: {text}")
    return tree


def quote_hint(text: str) -> str:
    """The end of the error for a text that is no expression, where a word of SQL in it may be a column's name (in a text of several statements it is not)."""
    bare = re.sub(r"\"[^\"]*\"|'[^']*'", "", text)
    if ";" in bare:
        return ""
    word = next((w for w in re.findall(WORD, bare) if w.lower() in NAMES), None)
    return f"; if {word} is a column here, write it in quotes: \"{word}\"" if word else ""
