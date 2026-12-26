"""How much one request may ask for. A request comes from outside (an assistant, an HTTP caller) and is compiled in the
caller's process: past one of these it is refused with a QueryError before anything is compiled or run, so that one
request cannot hold the process for minutes, exhaust its stack, or send a database a statement it refuses in its own
words. Far past what a person or an assistant writes; docs/reference.md lists them, docs/design/security.md says how
each was measured."""
from __future__ import annotations

from typing import Any

from .errors import QueryError

MAX_LIMIT = 100_000         # rows of an answer: `limit`
MAX_MEASURES = 500          # measures one request names: `measures`, `formulas` and `having` together (each ~1 ms to compile)
MAX_VALUES = 10_000         # values of `filters` (of the request and of its definitions), each a literal of the statement
MAX_BRANCHES = 50           # values of the parameters in `by` (of several: their combinations), each a statement of its own stacked with the others
MAX_TEXT = 4_000            # bytes of a text value in UTF-8: Oracle's longest literal (and VARCHAR2), the narrowest of the databases
MAX_DEPTH = 32              # nesting of a formula of the request (parentheses, calls) and of `filters` (or, and): the parser recurses
MAX_NESTING = 128           # lists and mappings of a request one inside another (32 levels of `or` and `and` are 64): what reads or repeats a value recurses
MAX_REFERENCES = 1_000      # measures a formula of the request reads once the formulas it names are written out (f2 = f1 + f1 doubles)
MAX_TOKENS = 1_000          # names, numbers and signs of one formula of the request
MAX_SQL = 20_000            # characters of a query from outside (difference_sql, read_sql): a query a person wrote is a few hundred


def too_deep(request: Any) -> bool:
    """Whether the lists and mappings of a request nest deeper than MAX_NESTING, looked at level by level, without recursion. Python 3.14 on Linux reads JSON nested 100 000 deep
    (json.loads of the versions before runs out of stack), and then the first check that repeats the value in its message ran out of it (26 Dec 2026)."""
    level = [request]
    for _ in range(MAX_NESTING):
        level = [v for x in level if isinstance(x, (dict, list, tuple)) for v in (x.values() if isinstance(x, dict) else x) if isinstance(v, (dict, list, tuple))]
        if not level:
            return False
    return True


def shallow(request: Any) -> None:
    """Refuse a request that is too_deep."""
    if too_deep(request):
        raise QueryError(f"query: lists and mappings at most {MAX_NESTING} deep, one inside another")


def capped(request: Any, max_rows: int) -> Any:
    """The request with `limit` at most max_rows + 1, for a server that shows at most max_rows (the one more tells that
    rows were cut): the MCP server read every row of a request by a key of millions of values into its memory before it
    cut the answer (3 million rows: 21 s and 680 MB). A limit that is not a whole number is left to the engine to refuse."""
    if not isinstance(request, dict):         # a server's request is JSON: a list of measures alone is a Python call's (engine/asked.py)
        raise QueryError("query: expected a mapping")
    if "experiment" in request or request.get("chart") is not None or request.get("others") or request.get("totals") == "shown":
        return request                    # the points of a chart refuse `limit` (a line with rows cut is another line) and are few already; an experiment answers a row per variant and key of by, and refuses limit: a cut row would hide an arm
    # (and with `others`, or a totals row of the rows shown, a smaller limit would count other rows there: the server cuts the rows itself)
    limit, most = request.get("limit"), min(max_rows + 1, MAX_LIMIT)
    if limit is None or (isinstance(limit, int) and not isinstance(limit, bool) and limit > most):
        return {**request, "limit": most}
    return request
