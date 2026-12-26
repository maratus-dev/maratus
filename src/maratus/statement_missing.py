"""What an answer says of codes of missing answers (`missing` of a table, model/missing.py): how many rows had no value, counted beside the
answer as the empty values an average skips are (statement_warned.py), or, where nothing is counted, which codes were read as empty."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from sqlglot import exp

from . import sqltree as t
from .catalog import base_measures
from .model import Model
from .model.missing import Codes, codes_read, given_a_value
from .notes import Note
from .resolve import _show
from .warned import Unanswered

if TYPE_CHECKING:
    from .statement_parts import Parts


def coded(model: Model, measure: str) -> str:
    """The codes a base measure's value may hold, in words (`-88, -99 of spend`); empty without any."""
    x = model.measures[measure]
    return _words(codes_read(model, x.expr, model.facts[str(x.fact)].table)) if x.base and x.fact in model.facts else ""


def coded_key(model: Model, key: str) -> str:
    """The same of a key of `by`: a dimension of a table."""
    d = model.dimensions.get(key)
    return "" if d is None or d.measure or not d.table else _words(codes_read(model, d.expr, d.table))


def _words(found: dict[str, Codes]) -> str:
    return ", ".join(f"{', '.join(map(str, codes))} of {column}" for column, codes in found.items())


def _hidden(model: Model, name: str) -> list[Note]:
    """MISSING_CODES for a dimension or a base measure whose SQL gives the rows without an answer a value: they are read, and look like answers."""
    d, x = model.dimensions.get(name), model.measures.get(name)
    if d is not None:
        text, table = (None if d.measure else d.expr), d.table
    else:
        text, table = (x.expr, model.facts[x.fact].table) if x is not None and x.base and x.fact in model.facts else (None, "")
    found = codes_read(model, text, table) if table else {}
    values = given_a_value(str(text), found) if found else {}
    if x is not None and x.agg == "sum":        # a sum of 1 and 0 counts the rows that meet the condition: an ELSE of 0 adds nothing
        values = {c: how for c, how in values.items() if how != "ELSE 0"}
    ways: dict[str, dict[str, Codes]] = {}
    for c, how in values.items():
        ways.setdefault(how, {})[c] = found[c]
    return [Note("MISSING_CODES", f"{name}: the rows without an answer ({_words(cs)}) {'have the value of its ' + how if how.startswith('ELSE') else f'are passed over by {how}, which takes the other columns'}, "
                                  f"as rows with an answer have; write `WHEN {next(iter(cs))} IS NULL THEN ...` first (NULL, or a group of their own)") for how, cs in ways.items()]


def codes_said(parts: Parts) -> list[tuple[Unanswered, str, str]]:
    """MISSING_CODES: per key of `by` that reads codes and fact, what is counted, in which part and by which of its keys. The codes of keys and
    measures that no part counts are said without a number."""
    model, q = parts.model, parts.q
    if not model.missing:
        return []
    out: list[tuple[Unanswered, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for part, i, places in parts.keyed:
        for j in places:
            fact = parts.b.fact(i).name
            if (fact, q.by[j]) not in seen:
                seen.add((fact, q.by[j]))
                out.append((Unanswered(q.by[j], fact, _show(i), coded_key(model, q.by[j])), part, f"k{j}"))
    counted = {i.measure for _, i, _ in parts.valued}
    parts.b.notes.extend(n for k in dict.fromkeys([*q.by, *(m for i in parts.insts for m in base_measures(model, i.measure))]) for n in _hidden(model, k))
    read = dict.fromkeys(m for i in parts.insts for n in (i.measure, *(i.per[:1] if i.per else ())) if n in model.measures for m in base_measures(model, n))
    parts.b.notes.extend(_uncounted([(k, coded_key(model, k)) for k in q.by if k not in {k for _, k in seen}] + [(m, coded(model, m)) for m in read if m not in counted]))
    return out


def _uncounted(read: Iterable[tuple[str, str]]) -> list[Note]:
    return [Note("MISSING_CODES", f"{name}: {codes} mean that there is no answer and are read as empty; the rows with one are not counted here")
            for name, codes in read if codes]


def keyed(parts: Parts, places: Sequence[int]) -> tuple[int, ...]:
    """The positions of `by` among `places` whose key reads codes."""
    return tuple(j for j in places if coded_key(parts.model, parts.q.by[j]))


def with_value(key: str) -> list[exp.Expr]:
    """The rows of a part, and those of them with a value of its key."""
    def rows() -> exp.Expr:
        return t.col("__h", quoted=False)
    return [t.agg("sum", rows()), t.agg("sum", t.case([(t.not_(t.is_null(t.col(key, quoted=False))), rows())], t.lit(0)))]
