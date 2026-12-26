"""What an answer says of a fact whose table holds totals beside the rows they are totals of (`stored_totals`): which rows were read."""
from __future__ import annotations

from .builder import _Builder
from .builder.total_rows import KindRead
from .notes import Note
from .resolve import Inst, _show


def stored_total_notes(b: _Builder, live: list[Inst], whole: str) -> None:
    """STORED_TOTALS: per fact, what each measure read of its total rows. `whole`: a level of total rows, whose rows the note of the breakdown tells of."""
    said: dict[str, dict[str, list[str]]] = {}
    for i in live:
        if reads := b.kinds_read(i):
            said.setdefault(b.fact(i).name, {}).setdefault("; ".join(map(_read, reads)), []).append(_show(i))
    if whole:
        return
    for fact, reads_ in said.items():
        held = "; ".join(f"{x.column}: {_values(x.values)}" for x in b.m.facts[fact].stored_totals)
        each = ". ".join(f"{', '.join(dict.fromkeys(shown))} {'reads' if len(set(shown)) == 1 else 'read'} {how}" for how, shown in reads_.items())
        b.notes.append(Note("STORED_TOTALS", f"{fact} holds totals among its rows ({held}), never added to the rows they are totals of: {each}"))


def _values(values: tuple[str | int | float | bool, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _read(r: KindRead) -> str:
    """What is read of one column, in words."""
    x = r.of
    if r.read == "each":
        return f"each value of {x.column} asked for on a row of its own, the total among them"
    if r.read == "total":
        return f"'{r.value}' of {x.column}"
    text = f"the rows of {x.column} other than {_values(x.values)}"
    if r.keyed and x.default == "total":
        text += f" (a total row reads '{x.values[0]}' itself, which may be more than their sum: values withheld, or in no group)"
    return text
