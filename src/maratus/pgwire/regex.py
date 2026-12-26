"""Regular expressions of catalog queries (`~`, `!~`), matched by an automaton in time linear in the text, as RE2 (the
engine of DuckDB and ClickHouse) does, never by backtracking: Python's `re` holds the interpreter while it backtracks,
and a client's `(a+)+$` on 30 letters stopped every connection of the endpoint for minutes.

The syntax is the part of PostgreSQL's that tools send (psql's `\\d` patterns, `!~ '^pg_toast'`): literals and escapes,
`.`, bracket expressions (ranges, `[:alpha:]`, `\\d \\w \\s`), `^` `$` `\\A` `\\Z`, groups `( )` `(?: )`, `|`, and the
quantifiers `* + ? {m} {m,} {m,n}` (greedy or not: the same texts match). A back reference, a lookaround, a word
boundary or an embedded option is refused with PatternError. As in PostgreSQL's default mode, `.` and a negated bracket
match a line break too, and `^` `$` match only at the ends of the text.

The automaton is an NFA (Thompson's construction) run as a DFA built lazily: a set of NFA states per position, each new
(set, character) step computed once and cached. A pattern has at most MAX_STATES states, and a match does at most
MAX_WORK steps of building sets, so neither the pattern nor the text can make it slow."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Literal

MAX_PATTERN = 10_000          # characters of a pattern
MAX_STATES = 20_000           # states of its automaton (a{255}{255} would be 65 025)
MAX_WORK = 2_000_000          # states visited while building sets, in one match
MAX_CACHE = 50_000            # cached steps of one pattern
DUPMAX = 255                  # the largest bound of {m,n}, PostgreSQL's

Test = Callable[[str], bool]
Kind = Literal["char", "split", "bol", "eol", "match"]
BOUND = re.compile(r"\{(\d+)(,(\d*))?\}")
CLASSES: dict[str, Test] = {
    "d": str.isdigit, "D": lambda c: not c.isdigit(), "w": lambda c: c.isalnum() or c == "_", "W": lambda c: not (c.isalnum() or c == "_"),
    "s": str.isspace, "S": lambda c: not c.isspace(),
}
POSIX: dict[str, Test] = {
    "alpha": str.isalpha, "digit": str.isdigit, "alnum": str.isalnum, "upper": str.isupper, "lower": str.islower, "space": str.isspace,
    "punct": lambda c: c.isprintable() and not c.isalnum() and not c.isspace(), "xdigit": lambda c: c in "0123456789abcdefABCDEF",
    "word": CLASSES["w"], "blank": lambda c: c in " \t", "cntrl": lambda c: not c.isprintable(), "print": str.isprintable,
    "graph": lambda c: c.isprintable() and not c.isspace(),
}
CONTROL = {"n": "\n", "t": "\t", "r": "\r", "f": "\f", "v": "\v", "e": "\x1b", "a": "\x07"}


class PatternError(ValueError):
    """A pattern the endpoint does not match: outside the syntax above, or too big."""


def matches(pattern: str, text: str) -> bool:
    """Does `text` contain a match of `pattern` (PostgreSQL's `text ~ pattern`)?"""
    return _compiled(pattern).search(text)


@lru_cache(maxsize=256)
def _compiled(pattern: str) -> Automaton:
    if len(pattern) > MAX_PATTERN:
        raise PatternError(f"a regular expression of more than {MAX_PATTERN:,} characters")
    return Automaton.of(_Parser(pattern).parse())


# ---------------------------------------------------------------------------------------------------- the syntax tree

@dataclass(frozen=True, slots=True)
class Char:
    test: Test


@dataclass(frozen=True, slots=True)
class Anchor:
    kind: Literal["bol", "eol"]


@dataclass(frozen=True, slots=True)
class Seq:
    items: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class Alt:
    branches: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class Repeat:
    item: Node
    least: int
    most: int | None           # None: no upper bound


Node = Char | Anchor | Seq | Alt | Repeat


def _literal(c: str) -> Test:
    return lambda x: x == c


def _any(_: str) -> bool:
    return True


class _Parser:
    def __init__(self, text: str):
        self.s, self.i = text, 0

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def parse(self) -> Node:
        if self.s.startswith("***"):
            raise PatternError("a director (***) is not supported")
        node = self.alternatives()
        if self.i != len(self.s):
            raise PatternError(f"parentheses () not balanced at {self.i}")
        return node

    def alternatives(self) -> Node:
        branches = [self.sequence()]
        while self.peek() == "|":
            self.i += 1
            branches.append(self.sequence())
        return branches[0] if len(branches) == 1 else Alt(tuple(branches))

    def sequence(self) -> Node:
        items: list[Node] = []
        while self.i < len(self.s) and self.s[self.i] not in "|)":
            items.append(self.quantified())
        return Seq(tuple(items))

    def quantified(self) -> Node:
        node = self.atom()
        while True:
            c = self.peek()
            if c in ("*", "+", "?"):
                least, most = {"*": (0, None), "+": (1, None), "?": (0, 1)}[c]
                self.i += 1
            elif c == "{" and (bound := self.bound()) is not None:
                least, most = bound
            else:
                return node
            if isinstance(node, Anchor):
                raise PatternError("a quantifier after an anchor")
            if self.peek() == "?":                  # not greedy: whether the text matches does not change
                self.i += 1
            node = Repeat(node, least, most)

    def bound(self) -> tuple[int, int | None] | None:
        m = BOUND.match(self.s, self.i)
        if m is None:
            return None
        least = int(m[1])
        most = least if m[2] is None else int(m[3]) if m[3] else None
        if least > DUPMAX or (most is not None and (most > DUPMAX or most < least)):
            raise PatternError(f"invalid repetition count {m[0]} (at most {DUPMAX})")
        self.i = m.end()
        return least, most

    def atom(self) -> Node:
        c = self.s[self.i]
        self.i += 1
        match c:
            case "(":
                if self.s.startswith("?:", self.i):
                    self.i += 2
                elif self.peek() == "?":
                    raise PatternError("lookarounds and embedded options (?...) are not supported")
                inner = self.alternatives()
                if self.peek() != ")":
                    raise PatternError("parentheses () not balanced")
                self.i += 1
                return inner
            case ".":
                return Char(_any)
            case "^" | "$":
                return Anchor("bol" if c == "^" else "eol")
            case "[":
                return Char(self.bracket())
            case "\\":
                return self.escape()
            case "*" | "+" | "?":
                raise PatternError(f"quantifier operand invalid ({c} with nothing before it)")
            case _:
                return Char(_literal(c))

    def escape(self) -> Node:
        if self.i >= len(self.s):
            raise PatternError("invalid escape \\ sequence at the end")
        c = self.s[self.i]
        self.i += 1
        if c in CLASSES:
            return Char(CLASSES[c])
        if c in ("A", "Z"):
            return Anchor("bol" if c == "A" else "eol")
        if c in CONTROL:
            return Char(_literal(CONTROL[c]))
        if c.isalnum():
            raise PatternError(f"the escape \\{c} is not supported (back references, word boundaries, codes)")
        return Char(_literal(c))

    def bracket(self) -> Test:
        negate = self.peek() == "^"
        if negate:
            self.i += 1
        chars: set[str] = set()
        ranges: list[tuple[str, str]] = []
        tests: list[Test] = []
        first = True
        while True:
            if self.i >= len(self.s):
                raise PatternError("brackets [] not balanced")
            if self.s[self.i] == "]" and not first:
                self.i += 1
                break
            first = False
            if self.s.startswith("[:", self.i):
                end = self.s.find(":]", self.i + 2)
                name = self.s[self.i + 2:end] if end > 0 else ""
                if name not in POSIX:
                    raise PatternError(f"invalid character class [:{name}:]")
                tests.append(POSIX[name])
                self.i = end + 2
                continue
            low = self.member()
            if isinstance(low, str) and self.peek() == "-" and self.i + 1 < len(self.s) and self.s[self.i + 1] != "]":
                self.i += 1
                high = self.member()
                if not isinstance(high, str) or high < low:
                    raise PatternError(f"invalid character range {low}-{high if isinstance(high, str) else '?'}")
                ranges.append((low, high))
            elif isinstance(low, str):
                chars.add(low)
            else:
                tests.append(low)
        return lambda x: (x in chars or any(a <= x <= b for a, b in ranges) or any(t(x) for t in tests)) != negate

    def member(self) -> str | Test:
        """One character of a bracket expression, or the test of an escaped class (\\d)."""
        c = self.s[self.i]
        self.i += 1
        if c != "\\" or self.i >= len(self.s):
            return c
        e = self.s[self.i]
        self.i += 1
        if e in CLASSES:
            return CLASSES[e]
        if e in CONTROL:
            return CONTROL[e]
        if e.isalnum():
            raise PatternError(f"the escape \\{e} is not supported in brackets")
        return e


# ---------------------------------------------------------------------------------------------------- the automaton

@dataclass(slots=True)
class Automaton:
    """Thompson's NFA of a pattern; `search` runs it as a lazily built DFA over sets of its states."""
    kinds: list[Kind] = field(default_factory=list)
    tests: list[Test | None] = field(default_factory=list)
    outs: list[list[int]] = field(default_factory=list)
    start: int = 0
    steps: dict[tuple[frozenset[int], str], frozenset[int]] = field(default_factory=dict)

    @classmethod
    def of(cls, tree: Node) -> Automaton:
        a = cls()
        match = a.add("match")
        a.start = a.emit(tree, match)
        return a

    def add(self, kind: Kind, test: Test | None = None, outs: list[int] | None = None) -> int:
        if len(self.kinds) >= MAX_STATES:
            raise PatternError(f"the regular expression is too big (more than {MAX_STATES:,} states)")
        self.kinds.append(kind)
        self.tests.append(test)
        self.outs.append(outs or [])
        return len(self.kinds) - 1

    def emit(self, node: Node, after: int) -> int:
        """The first state of `node`, whose match goes on to `after`."""
        match node:
            case Char(test):
                return self.add("char", test, [after])
            case Anchor(kind):
                return self.add(kind, None, [after])
            case Seq(items):
                for item in reversed(items):
                    after = self.emit(item, after)
                return after
            case Alt(branches):
                return self.add("split", None, [self.emit(b, after) for b in branches])
            case Repeat(item, least, most):
                if most is None:
                    loop = self.add("split")
                    self.outs[loop] = [self.emit(item, loop), after]
                    entry = loop
                else:
                    entry = after
                    for _ in range(most - least):
                        entry = self.add("split", None, [self.emit(item, entry), after])
                for _ in range(least):
                    entry = self.emit(item, entry)
                return entry
        raise AssertionError(node)

    def closure(self, states: list[int], at_start: bool, at_end: bool, work: list[int]) -> frozenset[int]:
        """The states reached from `states` without reading a character: the ones that read one, the match, and the
        `$` not yet passed (passed at the end of the text)."""
        seen: set[int] = set()
        out: set[int] = set()
        stack = list(states)
        while stack:
            s = stack.pop()
            if s in seen:
                continue
            seen.add(s)
            work[0] += 1
            if work[0] > MAX_WORK:
                raise PatternError("the regular expression is too complex for this text")
            match self.kinds[s]:
                case "split":
                    stack.extend(self.outs[s])
                case "bol":
                    if at_start:
                        stack.extend(self.outs[s])
                case "eol":
                    if at_end:
                        stack.extend(self.outs[s])
                    else:
                        out.add(s)
                case "char" | "match":
                    out.add(s)
        return frozenset(out)

    def search(self, text: str) -> bool:
        work = [0]
        current = self.closure([self.start], True, False, work)
        again = self.closure([self.start], False, False, work)          # a match may start at any later position
        for ch in text:
            if 0 in current:                                             # state 0 is the match
                return True
            if not current and not again:
                return False
            key = (current, ch)
            step = self.steps.get(key)
            if step is None:
                moved = [self.outs[s][0] for s in current if self.kinds[s] == "char" and self.tests[s](ch)]   # type: ignore[misc]
                step = self.closure(moved + [self.start], False, False, work)
                if len(self.steps) >= MAX_CACHE:
                    self.steps.clear()
                self.steps[key] = step
            current = step
        return 0 in self.closure(list(current), not text, True, work)
