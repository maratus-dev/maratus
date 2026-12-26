"""What an answer says of a fact that holds several publications of a record (`versions`): which version was read."""
from __future__ import annotations

from .builder import _Builder
from .errors import Conflict
from .model.refs import VersionWord
from .notes import Note
from .resolve import Inst, _show


def version_notes(b: _Builder, live: list[Inst], merge: bool, whole: str) -> None:
    """VERSIONS: per fact and version read, the measures that read it. Refused: small groups merged into one row, whose rows
    would be of several versions of a record. `whole`: a level of total rows, whose rows the note of the breakdown tells of."""
    said: dict[str, dict[str, list[str]]] = {}
    for i in live:
        f = b.fact(i)
        if f.versions is None:
            continue
        keys = b.version_keys(i)
        if merge and keys:
            raise Conflict(f"{_show(i)} by {', '.join(keys)}: a row there is a version of its records, and groups merged into one row "
                           f"would add versions up: ask without {b.merger}")
        said.setdefault(f.name, {}).setdefault(_read(i.version or f.versions.default, keys, b.version_filters(i)), []).append(_show(i))
    if whole:
        return
    for fact, reads in said.items():
        v = b.m.facts[fact].versions
        assert v is not None
        record = f"a record: {', '.join(v.per)}; its versions: {', '.join(v.version)}{', ' + ' < '.join(map(str, v.values)) if v.values else ''}"
        each = "; ".join(f"{', '.join(dict.fromkeys(shown))} {'reads' if len(set(shown)) == 1 else 'read'} {how}" for how, shown in reads.items())
        b.notes.append(Note("VERSIONS", f"{fact} holds several versions of a record ({record}), and they are never added up: {each}"))


def _read(word: VersionWord, keys: list[str], filtered: list[str]) -> str:
    """Which version a measure reads, in words."""
    read = "the version before the last" if word == "previous" else f"the {word} version"
    text = f"{read} of each record"
    if keys:
        text += f" within each value of {', '.join(keys)} (these rows do not add up to a total row, which reads {read} of all)"
    if filtered:
        text += f", among those the conditions on {', '.join(filtered)} keep"
    return text + (" (a record with one version has none before it, and is not counted there)" if word == "previous" else "")
