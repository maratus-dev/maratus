"""Text written to a stream whose encoding does not hold it all: `python ask.py > out.txt` on Windows writes the code page of the system (cp1251, cp1252), where a
city `Łódź` stopped the printing. A character the stream has no code for is written as its escape (`\\u0141`), the form JSON and YAML read back between
quotes, and two different values stay different; the rest is as it is. The encoding stays the caller's: PYTHONUTF8=1, or `encoding=` of the file, writes them all."""
from __future__ import annotations

import codecs
import io
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

ESCAPED, NOTED = "maratus.escaped", "maratus.noted"       # the error handlers' names in codecs
RAISE = ("strict", "surrogateescape")                    # what a stream does by itself with a character it has no code for: stops


def _escaped(e: UnicodeError) -> tuple[str, int]:
    if not isinstance(e, UnicodeEncodeError):
        raise e
    return json.dumps(e.object[e.start:e.end])[1:-1], e.end


codecs.register_error(ESCAPED, _escaped)


def every_character(stream: Any) -> bool:
    """Whether a stream holds every character: a Unicode one, or one that keeps text and names no encoding."""
    code = getattr(stream, "encoding", None)
    return not code or code.lower().startswith("utf")


def written(text: str, stream: Any) -> str:
    """The text as the stream can write it; a stream told what to do with such a character (`errors=`) does that."""
    code, errors = getattr(stream, "encoding", None) or "utf-8", getattr(stream, "errors", None) or "strict"
    errors = ESCAPED if errors in RAISE else errors
    return text.encode(code, errors).decode(code, errors)


@contextmanager
def escaping() -> Iterator[None]:
    """The command line's own output: everything printed inside is written so, and a line on stderr says it when a character was escaped."""
    out = sys.stdout
    if not isinstance(out, io.TextIOWrapper) or out.errors not in RAISE:
        yield
        return
    before, met = out.errors, list[str]()

    def noted(e: UnicodeError) -> tuple[str, int]:
        text, end = _escaped(e)
        met.append(text)
        return text, end
    codecs.register_error(NOTED, noted)
    out.reconfigure(errors=NOTED)
    try:
        yield
    finally:
        out.reconfigure(errors=before)
        if met:
            print(f"note: the output is written in {out.encoding}, which does not have every character of it: {met[0]} stands for what it lacks; "
                  "set PYTHONUTF8=1 to write UTF-8", file=sys.stderr)
