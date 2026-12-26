"""The entity of a fact's rows left out of a statement that carries it and reads it nowhere, when it is read through a join (model/joined.py).

Every CTE of a fact's rows names their entity (`__entity`), and every part passes it on: a column of the table costs nothing there. Read through a join it costs that
join, of the orders and of the customers, in each question that asks nothing of persons. So it is empty where nothing but such passing on is found; at any other mention
(a condition, a key, a DISTINCT, a UNION, a text of the model, the answer's own columns) it stays."""
from __future__ import annotations

from collections.abc import Sequence

from sqlglot import exp

from .model.joined import JOINED
from .sqltree import Text

ENTITY = "__entity"


def without_unread_entity(trees: Sequence[exp.Expr]) -> None:
    """The trees with an entity read through a join empty where nothing reads it, in place."""
    given: list[exp.Alias] = []
    for tree in trees:
        for n in tree.walk():
            if isinstance(n, Text):
                if ENTITY in str(n.this):
                    return
            elif isinstance(n, exp.Identifier) and n.this == ENTITY:
                at = n.parent                    # the name of a column that is given, or the column read
                if isinstance(at, exp.Alias) and isinstance(at.this, exp.Column) and at.this.name.startswith(JOINED):
                    given.append(at)
                elif not _passed_on(at.parent if isinstance(at, exp.Column) and isinstance(at.parent, exp.Alias) and at.parent.alias == ENTITY else at):
                    return
    for x in given:
        x.set("this", exp.Null())


def _passed_on(column: exp.Expr | None) -> bool:
    """Whether a column stands only among those a query of FROM or of a WITH gives to the one around it."""
    s = column.parent if column is not None else None
    if not isinstance(s, exp.Select) or column is None or column.arg_key != "expressions" or s.args.get("distinct") is not None:
        return False
    around = s.parent
    return isinstance(around, exp.CTE) or isinstance(around, exp.Subquery) and isinstance(around.parent, (exp.From, exp.Join))
