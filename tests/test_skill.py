"""The skill shipped for an assistant: its front matter, its examples sent to the server, the words it teaches."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from conftest import MODEL

from maratus import NOTE_CODES, QUERY_ERRORS, Engine
from maratus.__main__ import main
from maratus.mcp_words import INSTRUCTIONS
from maratus.so_far import CODE as PERIOD_NOT_OVER

SKILL = Path(__file__).resolve().parents[1] / "src" / "maratus" / "skills" / "measures" / "SKILL.md"
TEXT = SKILL.read_text(encoding="utf-8")


def test_the_front_matter_is_one_a_reader_of_skills_takes():
    """A folder named as the skill, `name` of small letters and hyphens, `description` of at most 1,024 characters that says when to use it."""
    import yaml
    head = yaml.safe_load(TEXT.split("---")[1])
    assert set(head) == {"name", "description"} and head["name"] == SKILL.parent.name and re.fullmatch(r"[a-z0-9-]{1,64}", head["name"])
    assert len(head["description"]) <= 1024 and "Use whenever" in head["description"]
    assert len(TEXT.splitlines()) < 200


def test_the_examples_are_answered(con):
    """Each request the skill shows is one the server answers on the shop, with the topic-less schema."""
    pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.mcp_server import server
    shown = [(tool or "query", json.loads(body)) for tool, body in re.findall(r"```json ?(\w*)\n(.*?)```", TEXT, re.DOTALL)]
    assert [t for t, _ in shown] == ["query"] * 5 + ["why"] * 3

    async def run():
        async with Client(server(Engine.from_file(MODEL, con=con))) as c:
            return [await c.call_tool(tool, {"request": x} if tool == "query" else x) for tool, x in shown], {t.name for t in (await c.list_tools()).tools}
    answers, tools = asyncio.run(run())
    for (_, given), a in zip(shown, answers, strict=True):
        assert not a.is_error, (given, "".join(c.text for c in a.content))
        assert a.structured_content["rows"] or any(n["code"] == "WITHIN_NOISE" for n in a.structured_content["notes"]), given
    named = set(re.findall(r"`(\w+)(?:\([^`]*\))?`", TEXT))
    assert tools <= named and not named & {"request_schema", "explain", "examples", "compile", "change_by", "mix_rate", "drivers", "difference", "revision"}


def test_the_codes_it_names_are_the_engine_s():
    codes = set(re.findall(r"\b[A-Z]{2,}(?:_[A-Z]+)+\b|\bCAVEAT\b|\bCONFLICT\b", TEXT))
    assert len(codes) > 12 and codes <= {*NOTE_CODES, *QUERY_ERRORS, PERIOD_NOT_OVER}


def test_an_assistant_is_told_when_to_stop():
    """The skill said it and the server's own instructions did not: an assistant that reads no skills went on asking."""
    said = "After three refusals of one question stop, and say what you tried."
    assert said in TEXT and said in INSTRUCTIONS


def test_the_command_writes_it_where_skills_are_read(tmp_path, capsys):
    assert main(["skill"]) == 0 and capsys.readouterr().out == TEXT
    assert main(["skill", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "measures" / "SKILL.md").read_text(encoding="utf-8") == TEXT
