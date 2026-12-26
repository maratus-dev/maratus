"""Only the columns a statement reads of a table of groups (derived_groups.py).

Every reading of such a table writes its grouping in FROM, before the builder knows what the rest of the statement will read of it, so it is first written
whole and recorded (`grouping`, as recorded.py records the tables). When the statement is there, each recorded text is replaced by the same grouping with the
columns whose names stand somewhere else in the statement: a name that only looks like a column's keeps the column, so none that is read is ever left out. All the
readings of a table lose the same columns: DuckDB computes equal subqueries once.

The columns a table's rows have through their joins (joined_sql.py) are left out the same way, and the joins only they need with them.

A table given by SQL may read a table of groups by the places of its columns (`AS t(a, b)`): a statement that reads it computes them all."""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import replace

from sqlglot import exp

from .derived_groups import Groupings
from .joined_sql import NAME, only_read
from .sqltree import Text
from .statement_types import Drafted
from .unread_entity import without_unread_entity

WORD = re.compile(r"\w+")


def with_read_columns(answer: Drafted, found: Groupings) -> Drafted:
    """The statement and its probe with each table of groups computing the columns they read; the trees are changed in place."""
    keep_read_columns([x for x in (answer.statement, answer.probe) if x is not None], found)
    return answer


def keep_read_columns(trees: Sequence[exp.Expr], found: Groupings) -> None:
    """Each table of groups, and each with columns through joins, the trees read has the columns they read, in place."""
    _groups(trees, found)
    if not found.joined:
        return
    without_unread_entity(trees)
    nodes = [n for tree in trees for n in tree.walk()]
    texts = [n for n in nodes if isinstance(n, Text)]
    read = {(n.table, n.name) for n in nodes if isinstance(n, exp.Column)} | {w for n in texts for w in NAME.findall(str(n.this))}
    for n in texts:
        if (text := only_read(str(n.this), found.joined, read)) != n.this:
            n.set("this", text)


def _groups(trees: Sequence[exp.Expr], found: Groupings) -> None:
    groupings = [x for x in found.made if x.groups.table not in found.whole]
    if not groupings:
        return
    nodes = [n for tree in trees for n in tree.walk() if isinstance(n, (Text, exp.Identifier))]
    texts = [n for n in nodes if isinstance(n, Text)]
    named = {str(n.this).lower() for n in nodes if isinstance(n, exp.Identifier)}
    for x in reversed(groupings):                   # one made of another's groups first: it says what is read of that one
        others = [_bare(y.text) for y in found.made if x.text not in y.text and y is not x]
        words = named | _words((str(n.this) for n in texts), [_bare(x.text), *others])
        kept = tuple(c for c in x.groups.columns if c.name.lower() in words)
        if len(kept) == len(x.groups.columns):
            continue
        short = x.write(replace(x.groups, columns=kept))
        for n in texts:
            if _bare(x.text) in (text := str(n.this)):
                n.set("this", text.replace(_bare(x.text), _bare(short)))


def _bare(text: str) -> str:
    """The SELECT of a grouping without its parentheses, as it stands in a CTE too (written_once.py)."""
    return text[1:-1] if text.startswith("(") and text.endswith(")") else text


def _words(texts: Iterable[str], without: list[str]) -> set[str]:
    """The words of the texts, but for those of the groupings."""
    out: set[str] = set()
    for text in texts:
        for x in without:
            text = text.replace(x, " ")
        out.update(w.lower() for w in WORD.findall(text))
    return out
