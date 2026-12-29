"""`python -m maratus demo`: a small shop in memory and five questions whose first SQL gives a wrong number, beside the engine's answer
and a sentence why they differ. Nothing is read from the disk but the package itself; `--write DIR` leaves the shop, its model and a script to go on with."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
AS_OF = "2026-03-29"             # the shop's last day
WIDTH = 100                      # of the terminal the text fits


@dataclass(frozen=True, slots=True)
class Trap:
    """A question, the SQL one writes first, the request, and why the two numbers differ."""
    question: str
    sql: str
    request: dict[str, Any]
    why: str


TRAPS = (
    Trap("What did we earn each month, and what did the ads cost?", """
SELECT date_trunc('month', o.day) AS month, sum(o.amount) AS revenue, sum(a.cost) AS spend
FROM orders o JOIN ad_spend a USING (day) GROUP BY 1 ORDER BY 1""",
         {"measures": ["revenue", "spend"], "by": ["month"]},
         "The join pairs every order of a day with all four campaigns' costs of that day, so revenue is counted four times and the costs once per "
         "order. The engine counts orders and costs apart and puts the results side by side."),
    Trap("Is a customer worth less than before? Revenue in the first 30 days, by the month they came.", """
SELECT date_trunc('month', c.first_order) AS cohort_month,
       sum(o.amount) / count(DISTINCT c.customer_id) AS spend_in_30_days
FROM customers c JOIN orders o ON o.customer_id = c.customer_id AND o.day < c.first_order + 30
GROUP BY 1 ORDER BY 1""",
         {"measures": ["new_customers", "spend_per_customer@D30"], "by": ["cohort_month"]},
         "Nobody who came in March has lived 30 days by 29 March, so March did not fall, it is not known yet: the engine leaves it empty and says so in a note."),
    Trap("What is our average order?", """
SELECT avg(average_order) AS average_order
FROM (SELECT c.country, avg(o.amount) AS average_order
      FROM orders o JOIN customers c USING (customer_id) GROUP BY c.country)""",
         {"measures": ["aov"], "by": ["country"], "totals": True},
         "An average of the countries' averages gives a small country the weight of a large one. The engine's total row divides all the revenue by all the orders."),
    Trap("How much did each channel bring?", """
SELECT c.channel, sum(o.amount) AS revenue
FROM orders o JOIN campaigns c USING (campaign_id) GROUP BY 1 ORDER BY 1""",
         {"measures": ["revenue"], "by": ["channel"]},
         "Campaign 3 stands twice in the table of campaigns, so each of its orders is counted twice. The engine found the repeated key when it connected, reads the "
         "table one row per campaign, and says so in a note."),
    Trap("How many customers bought something this quarter?", """
SELECT sum(buyers) AS buyers
FROM (SELECT date_trunc('month', day) AS month, count(DISTINCT customer_id) AS buyers
      FROM orders GROUP BY 1)""",
         {"measures": ["buyers"], "by": ["month"], "totals": True},
         "Who bought in January and in February is in both months, so the months do not add up to the quarter. The engine's total row counts each customer once."),
)


def shop(con: Any) -> None:
    """The shop's tables, made on the connection."""
    con.execute((HERE / "shop.sql").read_text(encoding="utf-8"))


def asked(trap: Trap) -> dict[str, Any]:
    return {**trap.request, "as_of": AS_OF}


def _request(asked: dict[str, Any]) -> str:
    """The request as JSON, its day on a line of its own where one line would run out of a terminal."""
    line = json.dumps(asked)
    return line if len(line) <= WIDTH - 4 else line.replace(', "as_of"', ',\n "as_of"')


def text(stream: Any = None) -> str:
    """The five traps, for a terminal; the tables as `stream` can write them."""
    from ..engine import Engine
    from ..engine.core import _duckdb
    from ..result import Result
    con = _duckdb().connect()
    shop(con)
    engine = Engine.from_file(HERE / "model.yaml", con=con)
    out = ["A shop made in memory: 240 customers, their orders of 1 January to 29 March 2026, four ad campaigns.",
           "Five questions, each with the SQL one writes first and the engine's answer to the same question."]
    for n, trap in enumerate(TRAPS, 1):
        cur = con.execute(trap.sql)
        first = Result(tuple(d[0] for d in cur.description), tuple(tuple(_day(v) for v in r) for r in cur.fetchall()), (), trap.sql)
        answer = engine.run(asked(trap))
        out += ["", "-" * WIDTH, *_wrapped(f"{n}. {trap.question}"), "", "The SQL one writes first:", *_indented(trap.sql.strip()), "", *_indented(first.text_for(stream)),
                "", "The request:", *_indented(_request(asked(trap))), "", *_indented(answer.text_for(stream).split("\nnote: ")[0]), "", *_wrapped(f"Why: {trap.why}")]
    con.close()
    return "\n".join([*out, "", "-" * WIDTH, *NEXT]) + "\n"


NEXT = ("The model is a page of YAML that says what the tables are; no line of it is about these traps.",
        "To go on with it:",
        "    python -m maratus demo --write DIR    # the model, the data and a script")

SCRIPT = '''"""The demo's shop: change the request, or the model beside this file, and run it again."""
from pathlib import Path

from maratus import Engine

here = Path(__file__).parent
engine = Engine.from_file(here / "model.yaml", con=str(here / "shop.duckdb"))
request = {"measures": ["revenue", "aov", "spend_per_customer@D30"], "by": ["country"], "totals": True, "as_of": "2026-03-29"}
engine.show(request)
print()
print(engine.explain("spend_per_customer@D30"))        # what a name counts
# print(engine.sql(request))             # the one statement behind the answer
# print(engine.rows(request, {"country": "CH"}, "revenue"))      # the orders behind a number
'''


def write(folder: Path) -> list[Path]:
    """The model, the shop as a DuckDB file and a script, written into the folder; a file already there is never written over."""
    from ..engine.core import _duckdb
    duckdb = _duckdb()
    model, data, script = (folder / n for n in ("model.yaml", "shop.duckdb", "ask.py"))
    if there := [p for p in (model, data, script) if p.exists()]:
        raise FileExistsError(f"{there[0]} is there already: give another folder")
    folder.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(data))
    try:
        shop(con)
    finally:
        con.close()
    model.write_text((HERE / "model.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    script.write_text(SCRIPT, encoding="utf-8")
    return [model, data, script]


def _day(v: Any) -> Any:
    """date_trunc gives a timestamp for a timestamp; the first of a month is a day here."""
    return v.date() if hasattr(v, "date") else v


def _indented(block: str) -> list[str]:
    return [f"    {line}".rstrip() for line in block.splitlines()]


def _wrapped(paragraph: str) -> list[str]:
    import textwrap
    return textwrap.wrap(paragraph, WIDTH)


__all__ = ["AS_OF", "TRAPS", "Trap", "asked", "shop", "text", "write"]
