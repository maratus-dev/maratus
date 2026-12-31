"""docs/reference.md describes every key a model and a request take, and no other."""
from __future__ import annotations

import re
from pathlib import Path

from maratus.compiler import QUERY_ERRORS, REQUEST_KEYS
from maratus.model import MODEL_KEYS
from maratus.notes import CODES

REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "reference.md"


def documented() -> dict[str, list[str]]:
    """Section heading -> the keys in the first column of its table."""
    out: dict[str, list[str]] = {}
    section = None
    for line in REFERENCE.read_text(encoding="utf-8").splitlines():
        if line.startswith("### "):
            section = line[4:].strip()
            out[section] = []
        elif section and (m := re.match(r"\| `([a-z_]+)` \|", line)):
            out[section].append(m[1])
    return out


def test_the_reference_has_every_key_of_the_code_and_no_other():
    docs = documented()
    for section, keys in [*MODEL_KEYS.items(), ("request", REQUEST_KEYS)]:
        assert section in docs, f"docs/reference.md has no section ### {section}"
        assert sorted(docs[section]) == sorted(keys), f"### {section}: documented {docs[section]}, the code takes {list(keys)}"


def _section(name: str) -> str:
    return REFERENCE.read_text(encoding="utf-8").split(f"### {name}\n", 1)[1].split("\n### ", 1)[0]


def test_the_reference_has_every_code_of_a_note():
    text = _section("notes")
    assert re.findall(r"^\| `([A-Z_]+)` \|", text, re.MULTILINE) == list(CODES)


def test_the_reference_has_every_code_of_an_error():
    text = _section("errors")
    assert re.findall(r"^\| `([A-Z_]+)` \|", text, re.MULTILINE) == list(QUERY_ERRORS)


def test_what_is_experimental_is_labelled_on_its_own_page():
    """Every part the reference lists as experimental says so where it is described, and no page says it of a part the list has not."""
    text = REFERENCE.read_text(encoding="utf-8").split("## The core, and what is experimental\n", 1)[1].split("\n## ", 1)[0]
    listed = [(m[1], m[2]) for m in re.finditer(r"^\| [^|]+ \| [^|]+ \| \[\w+\]\((\w+\.md)(?:#([\w-]+))?\) \|$", text, re.MULTILINE)]
    assert len(listed) == 7
    label = "*Experimental ([what that means](reference.md#the-core-and-what-is-experimental)).*"
    found = {p.name: p.read_text(encoding="utf-8") for p in REFERENCE.parent.glob("*.md")}
    for page, heading in listed:
        part = found[page]
        if heading:
            part = next(s for s in re.split(r"(?m)^(?=## )", part) if re.sub(r"[^\w\- ]", "", s.splitlines()[0][3:].lower()).replace(" ", "-") == heading)
        assert label in part, f"docs/{page}#{heading or ''} does not say that it is experimental"
    assert sum(t.count(label) for t in found.values()) == len(listed)
