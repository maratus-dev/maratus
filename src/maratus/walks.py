"""The walks that apply a rule to a tree, mostly a dialect's rules to a statement. A statement holds some 2 000 nodes and a
database has up to 25 rules: sqlglot's walk() and transform() visit every node through a generator and call the rule on
each, which was most of a compilation for SQL Server. Here a rule says the kinds of nodes it may change (`on`) and is called
on those only, in the same order as sqlglot would."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import cache
from typing import TypeVar, cast

from sqlglot import exp

E = TypeVar("E", bound=exp.Expr)

Rule = Callable[[exp.Expr], exp.Expr]      # the node itself (changed in place or not), or the one to put in its place
Kinds = tuple[type[exp.Expr], ...]

_KINDS: dict[Rule, Kinds] = {}


def on(*kinds: type[exp.Expr]) -> Callable[[Rule], Rule]:
    """Marks a rule that returns every node of another kind as it is (tests/test_walks.py checks it does)."""
    def mark(rule: Rule) -> Rule:
        _KINDS[rule] = kinds
        return rule
    return mark


def kinds_of(rule: Rule) -> Kinds:
    return _KINDS.get(rule, (exp.Expr,))


@cache
def _classes(kinds: Kinds) -> frozenset[type[exp.Expr]]:
    """The classes that are one of the kinds: a set, faster to look a node's class up in than isinstance of the kinds."""
    out: set[type[exp.Expr]] = set()
    left = list(kinds)
    while left:
        if (c := left.pop()) not in out:
            out.add(c)
            left += c.__subclasses__()
    return frozenset(out)


def nodes(tree: exp.Expr) -> list[exp.Expr]:
    """Every node of the tree, in the order of its walk() (breadth first: a node before those inside it)."""
    out = [tree]
    for node in out:                       # the list grows while it is read
        for value in node.args.values():
            if type(value) is list:
                out += [v for v in value if isinstance(v, exp.Expr)]
            elif isinstance(value, exp.Expr):
                out.append(value)
    return out


def find(tree: exp.Expr, *kinds: type[E]) -> list[E]:
    """Every node of the kinds in the tree, as its find_all() gives them."""
    classes = _classes(kinds)
    return [cast(E, n) for n in nodes(tree) if type(n) in classes]


def rewritten(tree: exp.Expr, rule: Rule, *kinds: type[exp.Expr]) -> exp.Expr:
    """tree.transform(rule, copy=False): the rule on each node before those inside it, and not inside a node it put in place
    of another. `kinds` for a rule without a mark of its own (a method)."""
    classes = _classes(kinds or kinds_of(rule))
    root = tree
    left = [tree]
    while left:
        node = left.pop()
        if type(node) in classes:
            parent, key, index = node.parent, node.arg_key, node.index
            new = rule(node)
            if new is not node:
                if node is tree:
                    root = new
                elif parent is not None and key:
                    parent.set(key, new, index)
                continue
        for value in reversed(node.args.values()):
            if type(value) is list:
                left += [v for v in reversed(value) if isinstance(v, exp.Expr)]
            elif isinstance(value, exp.Expr):
                left.append(value)
    return root


def bottom_up(tree: exp.Expr, rules: Sequence[Rule]) -> exp.Expr:
    """The tree with each rule in turn applied to every node, those inside a node before it: a node the rule builds from its
    children holds them as the rule left them (transform goes the other way and does not visit inside a node it replaced)."""
    found: list[exp.Expr] | None = None
    for rule in rules:
        if found is None:
            found = nodes(tree)
            there = {type(n) for n in found}
        classes = _classes(kinds_of(rule))
        if classes.isdisjoint(there):      # nothing for the rule: the tree is as it was
            continue
        for node in reversed(found):
            if type(node) in classes:
                new = rule(node)
                if new is not node:
                    if node is tree:
                        tree = new
                    else:
                        node.replace(new)
        found = None
    return tree
