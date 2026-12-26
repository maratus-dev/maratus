"""A formula whose value is text: a CASE whose branches are words (`CASE WHEN revenue > 100 THEN 'big' ELSE 'small' END`), a label as
a column (SEMANTICS section 3). Text stands only as a branch of a CASE, such a CASE only as the whole formula or a branch of
another, and every branch of it is text or empty: a column has one type on every database."""
from __future__ import annotations

from collections.abc import Iterator

from sqlglot import exp

from .formula import REF, Formula, parse_formula
from .model import Model


def value_position(node: exp.Expr, root: exp.Expr) -> bool:
    """Is the node the formula's value or a branch of a CASE that is (through parentheses)?"""
    while node is not root:
        parent = node.parent
        if isinstance(parent, exp.Paren) or (isinstance(parent, exp.Case) and node.arg_key == "default"):
            node = parent
        elif isinstance(parent, exp.If) and node.arg_key == "true" and isinstance(parent.parent, exp.Case):
            node = parent.parent
        else:
            return False
    return True


def _values(tree: exp.Expr) -> Iterator[exp.Expr]:
    """The values a formula can take: the branches of its CASEs, itself when it is none."""
    match tree:
        case exp.Paren():
            yield from _values(tree.this)
        case exp.Case():
            for i in tree.args.get("ifs") or []:
                yield from _values(i.args["true"])
            if (default := tree.args.get("default")) is not None:
                yield from _values(default)
        case _:
            yield tree


def _ref(node: exp.Expr) -> int | None:
    return int(node.name[len(REF):]) if isinstance(node, exp.Column) and not node.table and node.name.startswith(REF) else None


def _text(model: Model, f: Formula, leaf: exp.Expr) -> bool:
    if (j := _ref(leaf)) is not None:
        return is_label(model, f.refs[j].name)
    return isinstance(leaf, exp.Literal) and leaf.is_string


def is_label(model: Model, name: str) -> bool:
    """Is the measure a formula whose value is text?"""
    x = model.measures[name]
    if x.agg is not None or x.expr is None:
        return False
    f = parse_formula(x.expr, frozenset(model.measures))
    return any(_text(model, f, leaf) for leaf in _values(f.tree))


def label_problem(model: Model, name: str) -> str | None:
    """Why the formula of the request misuses text, in words; None when it does not."""
    x = model.measures[name]
    f = parse_formula(str(x.expr), frozenset(model.measures))
    for node in f.tree.walk():
        if (j := _ref(node)) is not None and is_label(model, f.refs[j].name) and not value_position(node, f.tree):
            return (f"formulas.{name}: {f.refs[j].name} is text, and a formula reads it only whole or as a branch of a CASE: compare or "
                    f"compute the measures its CASE reads instead")
    if not is_label(model, name):
        return None
    for leaf in _values(f.tree):
        if not (_text(model, f, leaf) or isinstance(leaf, exp.Null)):
            return (f"formulas.{name}: one branch is text and another is a number: a column has one type; write every branch as text "
                    f"('…') or NULL")
    return None
