"""The command `demo`: each of its five answers is what SQL written by hand gives, and what its first SQL gives is another number."""
from __future__ import annotations

import datetime as dt
import subprocess
import sys

import duckdb
import pytest

from maratus import Engine
from maratus.__main__ import main
from maratus.demo import HERE, TRAPS, asked, shop

JAN, FEB, MAR = dt.date(2026, 1, 1), dt.date(2026, 2, 1), dt.date(2026, 3, 1)
# the right numbers, each fact counted apart, by hand: in the order of TRAPS
RIGHT = (
    """SELECT m, r, s FROM (SELECT CAST(date_trunc('month', day) AS DATE) AS m, sum(amount) AS r FROM orders GROUP BY 1)
       JOIN (SELECT CAST(date_trunc('month', day) AS DATE) AS m, sum(cost) AS s FROM ad_spend GROUP BY 1) USING (m) ORDER BY m""",
    # a month whose last customer has lived 30 days: the days 0 to 29 after the first order are over by 29 March
    """SELECT CAST(date_trunc('month', c.first_order) AS DATE) AS m, count(*), CASE WHEN max(first_order) + 29 <= DATE '2026-03-29'
              THEN sum((SELECT sum(amount) FROM orders o WHERE o.customer_id = c.customer_id AND o.day - c.first_order BETWEEN 0 AND 29)) / count(*) END
       FROM customers c GROUP BY 1 ORDER BY 1""",
    """SELECT country, sum(amount) / count(*), false FROM orders JOIN customers USING (customer_id) GROUP BY 1
       UNION ALL SELECT NULL, sum(amount) / count(*), true FROM orders ORDER BY 1 NULLS LAST""",
    "SELECT CASE campaign_id WHEN 2 THEN 'social' WHEN 3 THEN 'email' ELSE 'search' END AS c, sum(amount) FROM orders GROUP BY 1 ORDER BY 1",
    """SELECT m, count(*), false FROM (SELECT DISTINCT CAST(date_trunc('month', day) AS DATE) AS m, customer_id FROM orders) GROUP BY m
       UNION ALL SELECT NULL, (SELECT count(*) FROM customers WHERE customer_id IN (SELECT customer_id FROM orders)), true ORDER BY 1 NULLS LAST""",
)


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    shop(con)
    yield con
    con.close()


def rows(found: list[tuple]) -> list[tuple]:
    return [tuple(round(float(v), 6) if isinstance(v, (int, float)) and not isinstance(v, bool) or hasattr(v, "as_tuple") else v.date() if isinstance(v, dt.datetime) else v for v in r)
            for r in found]


@pytest.mark.parametrize("n", range(5))
def test_the_answer_is_the_one_counted_by_hand(db, n):
    got = Engine.from_file(HERE / "model.yaml", con=db).run(asked(TRAPS[n]))
    assert rows(got.rows) == rows(db.execute(RIGHT[n]).fetchall())


def test_the_first_sql_falls_into_the_trap(db):
    first, right = ([rows(db.execute(sql).fetchall()) for sql in sqls] for sqls in ([t.sql for t in TRAPS], RIGHT))
    assert all(a[1] == 4 * b[1] and a[2] > 4 * b[2] for a, b in zip(first[0], right[0], strict=True))             # four campaigns a day
    assert first[1][:2] == [(m, v) for m, _, v in right[1][:2]] and first[1][2][1] < 0.75 * first[1][1][1] and right[1][2][2] is None     # a fall that is none
    assert first[2][0][0] > 1.3 * right[2][-1][1]
    assert [(a[0], a[1] / b[1]) for a, b in zip(first[3], right[3], strict=True)] == [("email", 2), ("search", 1), ("social", 1)]
    assert first[4][0][0] == sum(r[1] for r in right[4][:-1]) > 1.5 * right[4][-1][1]


def test_it_is_read_in_a_terminal(capsys):
    assert main(["demo"]) == 0
    text = capsys.readouterr().out
    assert max(map(len, text.splitlines())) <= 100
    assert text.count("The SQL one writes first:") == text.count("Why: ") == 5 and "note:" not in text
    for number in ("32,828", "8,207", "144.00", "92.72", "69.11", "18,648", "9,324", "371", "240"):
        assert number in text


def test_what_it_leaves_can_be_run(tmp_path, capsys):
    folder = tmp_path / "my shop"
    assert main(["demo", "--write", str(folder)]) == 0
    assert sorted(p.name for p in folder.iterdir()) == ["ask.py", "model.yaml", "shop.duckdb"]
    ran = subprocess.run([sys.executable, "-X", "utf8", str(folder / "ask.py")], capture_output=True, check=False, text=True, encoding="utf-8", timeout=60)
    assert ran.returncode == 0 and "spend_per_customer@D30" in ran.stdout, ran.stderr
    capsys.readouterr()
    (folder / "ask.py").write_text("mine", encoding="utf-8")
    assert main(["demo", "--write", str(folder)]) == 2 and "is there already" in capsys.readouterr().err
    assert (folder / "ask.py").read_text(encoding="utf-8") == "mine"
