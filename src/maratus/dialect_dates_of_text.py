"""DuckDB's SQL with the dates a model parses from text read once per distinct text (docs/design/written-once.md).

`strptime` stops the statement at a text that is no date, so DuckDB calls it for every row. `try_strptime` gives an empty value there, so DuckDB
calls it once for each text of a column's dictionary: a file with a month written as '202609' on 26 million rows has twelve. The text is
therefore parsed by `try_strptime`, and by `strptime` only where that gave nothing: the same values, and the same error.

ClickHouse and SQL Server parse by a format of their own (`parse_format`, STYLES); sqlglot writes the others."""
from __future__ import annotations

import re

TOKEN = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|/\*.*?\*/|\bstrptime\s*\(|[()]""", re.IGNORECASE | re.DOTALL)
PARSES = re.compile(r"\bstrptime\s*\(", re.IGNORECASE)


CLICKHOUSE = {"%M": "%i", "%B": "%M", "%-d": "%e", "%-m": "%c"}      # its names of minutes, of a month in words, of numbers without a zero
STYLES = {"%Y-%m-%d": 23, "%d.%m.%Y": 104, "%d/%m/%Y": 103, "%m/%d/%Y": 101, "%d-%m-%Y": 105, "%m-%d-%Y": 110, "%Y/%m/%d": 111, "%Y%m%d": 112,
          "%Y-%m-%d %H:%M:%S": 120}       # SQL Server's CONVERT knows formats by number, and no others


def parse_format(python: str) -> str:
    """A format of strptime as ClickHouse's parseDateTime reads it."""
    return re.sub(r"%-?.", lambda m: CLICKHOUSE.get(m[0], m[0]), python)


def parsed_once(sql: str) -> str:
    """The statement with each `strptime(x, format)` as `coalesce(try_strptime(x, format), strptime(x, format))`."""
    if not PARSES.search(sql):
        return sql
    out: list[str] = []
    done, depth = 0, 0
    begun: tuple[int, int, int] | None = None        # of the call being read: where it starts, where its arguments do, the parentheses open around it
    for m in TOKEN.finditer(sql):
        word = m[0]
        if word == ")":
            depth -= 1
            if begun is not None and depth == begun[2]:
                args = sql[begun[1]:m.start()]
                if not sql.endswith(f"try_strptime({args}), ", 0, begun[0]):        # written so already
                    out += [sql[done:begun[0]], f"coalesce(try_strptime({args}), strptime({args}))"]
                    done = m.end()
                begun = None
        elif word[-1] == "(" and word[0] not in "'\"-/":
            if len(word) > 1 and begun is None:
                begun = (m.start(), m.end(), depth)
            depth += 1
    return "".join([*out, sql[done:]])
