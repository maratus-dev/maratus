"""The list of mutations of tests/mutate.py follows the code: each one's text is still in its module, once, and the
mutated module compiles (a refactoring that moves the text says so here, not in a mutation run hours later)."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from mutate import _row, check, mutated, report
from mutations import AREAS, MUTATIONS, Mutation


def test_every_mutation_applies() -> None:
    assert check() == []


def test_the_list_covers_the_places_a_number_is_made() -> None:
    by_area = Counter(m.area for m in MUTATIONS)
    assert set(by_area) == set(AREAS)
    assert 40 <= len(MUTATIONS) <= 420         # each run is minutes: a new one replaces an old one that says the same


def test_a_text_found_twice_is_refused() -> None:
    m = Mutation("twice", "dialect", "dialect.py", "return", "return", "a word found many times", ("test_engine.py",))
    with pytest.raises(AssertionError, match="occurs"):
        mutated(m)


def test_the_report_counts_the_last_result_of_each_mutation(tmp_path: Path) -> None:
    rows = [{"id": "a", "area": "windows", "status": "survived"}, {"id": "a", "area": "windows", "status": "killed"},
            {"id": "b", "area": "windows", "status": "no effect"}, {"id": "c", "area": "trims", "status": "survived"}]
    (tmp_path / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    text = report(tmp_path)
    assert "| windows | 2 | 1 | 0 | 0 | 1 | 100% |" in text
    assert "| trims | 1 | 0 | 1 | 0 | 0 | 0% |" in text
    assert "| all | 3 | 1 | 1 | 0 | 1 | 50% |" in text
    assert _row("x", Counter({"killed": 3, "survived": 1, "equivalent": 2})) == "| x | 6 | 3 | 3 | 2 | 0 | 75% |"
