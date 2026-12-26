"""SQL of a dbt project as the model's: an expression of its database written in DuckDB's SQL, and a filter's `{{ Dimension('order__status') }}` as `{status}`.
The text is another's, so it is held to the list of what an expression of a document read untrusted may hold (osi/sql.py), and written anew from its tree."""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from ..osi.sql import ExpressionError, checked, duck
from .manifest import mappings

CALL = re.compile(r"\{\{\s*(\w+)\(\s*['\"]([^'\"]+)['\"]\s*([^)]*)\)\s*\}\}")
HELD = "held__"
INSTEAD = {"TimeDimension": "a condition on a date is the request's `period`, one on the days since a customer's first a life window (`@D7`, with an `entity`)",
           "Metric": "a value of a metric per group is a dimension from a measure (`{measure: orders@D30}`), a threshold of the largest a `trim`",
           "Entity": "a condition on a key is a dimension over its column"}


class Unsaid(ValueError):
    """What a model of this library does not say, or the draft does not read."""


def tree_of(text: str, dialect: str) -> exp.Expr:
    if "{{" in text or "{%" in text:
        raise Unsaid(f"holds Jinja ({text.strip()[:60]})")
    try:
        return checked(sqlglot.parse_one(text, read=dialect if dialect in sqlglot.Dialect.classes else None))
    except (SqlglotError, ExpressionError) as e:
        raise Unsaid(f"its SQL is not read: {str(e).splitlines()[0]}") from e


def sql_of(text: str, dialect: str) -> str:
    """An expression over the columns of a table, in DuckDB's SQL."""
    return duck(tree_of(text, dialect))


def condition(spec: Any, dialect: str, dimension: Callable[[str], str]) -> str | None:
    """The filters of a metric as one condition over dimensions of the model; None without any. `dimension`: `order__status` -> the model's name."""
    texts = [str(f.get("where_sql_template") or "") for f in mappings((spec or {}).get("where_filters") if isinstance(spec, dict) else None)]
    parts = [_condition(t, dialect, dimension) for t in texts if t.strip()]
    return " AND ".join(f"({p})" for p in parts) if len(parts) > 1 else parts[0] if parts else None


def _condition(text: str, dialect: str, dimension: Callable[[str], str]) -> str:
    names: list[str] = []

    def held(m: re.Match[str]) -> str:
        if m[1] != "Dimension" or m[3].strip():
            raise Unsaid(f"its filter reads {m[1]}('{m[2]}'): {INSTEAD.get(m[1], 'no condition on a dimension')}")
        names.append(dimension(m[2]))
        return f"{HELD}{len(names) - 1}"
    tree = tree_of(CALL.sub(held, text), dialect)
    if other := next((c.name for c in tree.find_all(exp.Column) if not c.name.lower().startswith(HELD)), None):
        raise Unsaid(f"its filter reads the column {other}, no dimension of a semantic model")
    return re.sub(rf'"?{HELD}(\d+)"?', lambda m: f"{{{names[int(m[1])]}}}", duck(tree), flags=re.IGNORECASE)
