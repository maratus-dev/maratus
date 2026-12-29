"""What is printed to a stream whose encoding does not hold it: `python ask.py > out.txt` on Windows is written in the code page of the system."""
from __future__ import annotations

import io
import json
import sys

import duckdb
import pytest

from maratus import Engine
from maratus.__main__ import main

MODEL = """
facts:
  orders: {table: orders, date: day}
dimensions:
  city: {table: orders, description: "Łódź and the rest"}
measures:
  revenue: {fact: orders, agg: sum, expr: amount}
"""
ASKED = {"measures": ["revenue"], "by": ["city"], "as_of": "2026-01-31"}


@pytest.fixture
def engine():
    con = duckdb.connect()
    con.execute("CREATE TABLE orders AS SELECT * FROM (VALUES (DATE '2026-01-03', 'Łódź', 10.0), (DATE '2026-01-04', 'Тверь', 5.0), (DATE '2026-01-05', NULL, 2.0)) t(day, city, amount)")
    return Engine.from_text(MODEL, con=con)


def stdout(monkeypatch, encoding: str, errors: str = "strict") -> io.TextIOWrapper:
    stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors=errors, newline="\n")
    monkeypatch.setattr(sys, "stdout", stream)
    return stream


def said(stream: io.TextIOWrapper) -> str:
    stream.flush()
    return stream.buffer.getvalue().decode(stream.encoding)


def test_show_prints_a_value_the_code_page_lacks(engine, monkeypatch):
    """The city as its escape, the Cyrillic one as it is, the empty key a dash every code page has; the columns stay aligned, the stream as it was."""
    stream = stdout(monkeypatch, "cp1251")
    engine.show(ASKED)
    rows = said(stream).splitlines()
    assert sorted(rows[2:5]) == ["-                       2.00", "\\u0141\\u00f3d\\u017a    10.00", "Тверь                   5.00"]
    assert (stream.encoding, stream.errors) == ("cp1251", "strict")


def test_show_to_a_unicode_stream_is_as_it_was(engine, monkeypatch):
    stream = stdout(monkeypatch, "utf-8")
    engine.show(ASKED)
    assert said(stream) == engine.run(ASKED).text() + "\n"
    assert "Łódź" in said(stream) and "—" in said(stream)


def test_what_the_caller_chose_for_such_a_character_is_kept(engine, monkeypatch):
    stream = stdout(monkeypatch, "cp1251", "replace")
    engine.show(ASKED)
    assert "?" in said(stream) and "\\u" not in said(stream)


def test_the_command_line_prints_it_too(tmp_path, monkeypatch, capsys):
    """Text, and JSON that reads back; one line on stderr says what the escapes are and how to have the letters."""
    model = tmp_path / "model.yaml"
    model.write_text(MODEL, encoding="utf-8")
    for command, more, code in (("describe", [], 0), ("nearest", ["--request", '{"measures": ["Łódź"]}', "--json"], 1)):
        stream = stdout(monkeypatch, "cp1251")
        assert main([command, str(model), *more]) == code
        assert "\\u0141\\u00f3d\\u017a" in said(stream) and (stream.encoding, stream.errors) == ("cp1251", "strict")
        (note,) = capsys.readouterr().err.splitlines()
        assert note == ("note: the output is written in cp1251, which does not have every character of it: \\u0141\\u00f3 stands for what it lacks; "
                        "set PYTHONUTF8=1 to write UTF-8")
    assert "Łódź" in json.dumps(json.loads(said(stream)), ensure_ascii=False)


def test_the_demo_on_an_old_console(monkeypatch, capsys):
    """The console's code page has no long dash: its tables show an empty value as `-`."""
    stream = stdout(monkeypatch, "cp866")
    assert main(["demo"]) == 0
    assert "\\u2014" not in said(stream) and "?         " not in said(stream) and any(row.endswith(" -") for row in said(stream).splitlines())
    assert capsys.readouterr().err == ""
