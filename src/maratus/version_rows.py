"""Rows a fact with `versions` counts twice (docs/design/versions.md). The model says that a version of a record is one row, or one
row per value of `lines`; a record with several is two publications that `version` does not tell apart, whose sum is the very error
`versions` is there for, or lines the model does not name. Nothing in a sum shows it, so the data profile counts such records, as it counts the
keys that repeat (repeated.py): KEY_REPEATED's sister, on every answer that reads the fact, and a problem of `check`."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from .formula import qualify
from .model import IDENT, Fact, Model
from .notes import Note

READ = "versions of "        # what recorded.py holds for a fact whose versions a statement chose among


def several_sql(f: Fact, rel: str) -> str:
    """How many records of the fact have several rows (of one line) in one version."""
    v = f.versions
    assert v is not None
    if all(IDENT.fullmatch(c) for c in (*v.per, *v.version)):
        rows, own, per = f"{rel} AS {f.table}", ", ".join([*v.per, *v.version, *v.lines]), ", ".join(v.per)
    else:                       # SQL among them: each value a column of the rows first, which every database groups by
        values = [f"({qualify(c, f.table)}) AS __v{n}" for n, c in enumerate((*v.per, *v.version, *v.lines))]
        rows = f"(SELECT {', '.join(values)} FROM {rel} AS {f.table}) AS __o"
        own, per = ", ".join(f"__v{n}" for n in range(len(values))), ", ".join(f"__v{n}" for n in range(len(v.per)))
    return f"SELECT count(*) FROM (SELECT {per} FROM (SELECT {own} FROM {rows} GROUP BY {own} HAVING count(*) > 1) AS __g GROUP BY {per}) AS __r"


def several_said(f: Fact, records: int) -> str:
    """What such records are, and how the model says which."""
    v = f.versions
    assert v is not None
    line = f" with the same {', '.join(v.lines)}" if v.lines else ""
    by = ", ".join(v.version)
    fix = (f"if they are two publications with the same {by}, add the column that tells them apart to `version`; if they are lines, to `lines`" if v.lines else
           f"if they are two publications with the same {by}, add the column that tells them apart to `version`; if they are lines of the record, name what "
           "tells them apart in `lines` where a publication replaces the whole record, in `per` where each line is published on its own")
    return (f"{records:,} {'record has' if records == 1 else 'records have'} several rows{line} in one version (a record: {', '.join(v.per)}; "
            f"its versions: {', '.join(v.version)}), and each of them is counted: {fix}")


def version_row_notes(model: Model, read: Sequence[str], counted: Mapping[str, int] | None, why: str, skipped: Mapping[str, str]) -> list[Note]:
    """VERSION_ROWS of the facts whose versions an answer read (`read`: as recorded); KEYS_NOT_CHECKED where nobody counted."""
    facts = [f for f in model.facts.values() if f.of is None and READ + f.name in read]
    out: list[Note] = []
    for f in facts:
        n = (counted or {}).get(f.name)
        if n:
            out.append(Note("VERSION_ROWS", f"{f.name}: {several_said(f, n)} (by the data profile)"))
        elif n is None:
            reason = why if counted is None else skipped.get(f.name, "not in the data profile")
            out.append(Note("KEYS_NOT_CHECKED", f"{f.name}: whether a version of a record is one row, as `versions` says, was not checked ({reason}): several "
                            "rows of one version are each counted; engine.read_profile(con) reads it, engine.check() looks"))
    return out
