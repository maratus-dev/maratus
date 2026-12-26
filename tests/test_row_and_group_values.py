"""Two needs that take no key of their own (docs/design/define-groups.md, "A value per entity and class, and a value of one row"), each counted by
hand: a share of days covered per patient AND class of medicines, and a blood pressure reading whose two numbers are rows of the source."""
from __future__ import annotations

import duckdb
import pytest

from maratus import Engine, build

ROWS = """
CREATE TABLE patients (id VARCHAR, born DATE, died DATE);
INSERT INTO patients VALUES ('ann', '1950-01-01', NULL), ('bob', '1950-01-01', NULL), ('cid', '1950-01-01', NULL), ('dan', '1950-01-01', '2020-01-10');
CREATE TABLE fills (patient VARCHAR, class VARCHAR, start DATE, stop DATE);
INSERT INTO fills VALUES ('ann', 'statins', '2019-12-01', '2020-01-11'), ('ann', 'statins', '2020-12-01', '2021-06-01'),
    ('bob', 'statins', '2020-12-22', NULL), ('bob', 'ras', '2020-12-12', '2020-12-14'), ('bob', 'ras', '2020-12-13', '2020-12-15'),
    ('cid', 'statins', '2019-01-01', '2019-06-01'), ('cid', 'statins', '2020-12-30', NULL), ('dan', 'ras', '2020-01-01', '2020-03-01');
CREATE TABLE results (patient VARCHAR, taken TIMESTAMP, code VARCHAR, value DOUBLE);
INSERT INTO results VALUES ('ann', '2020-03-01 09:00', 'sys', 150), ('ann', '2020-03-01 09:00', 'dia', 85), ('ann', '2020-09-01 09:00', 'sys', 130),
    ('bob', '2020-05-01 09:00', 'sys', 120), ('bob', '2020-05-01 09:00', 'dia', 80), ('bob', '2021-02-01 09:00', 'sys', 160), ('bob', '2021-02-01 09:00', 'dia', 99),
    ('cid', '2020-06-01 09:00', 'dia', 95), ('cid', '2020-06-01 09:00', 'sys', 135);
"""
MODEL = {
    "name": "clinic",
    "tables": {"patients": {"key": "id"}, "fills": {},
               "readings": {"groups": {"of": "results", "per": ["patient", "taken"], "columns": {"systolic": {"agg": "min", "expr": "value", "where": "code = 'sys'"},
                                                                                              "diastolic": {"agg": "min", "expr": "value", "where": "code = 'dia'"}}}}},
    "entity": {"table": "patients", "key": "id"},
    "facts": {"patients": {"table": "patients", "date": "born", "entity": "id"}, "results": {"table": "results", "date": "taken", "entity": "patient"},
              "readings": {"table": "readings", "date": "taken", "entity": "patient"},
              "supply": {"table": "fills", "from": "start", "to": "stop", "entity": "patient", "latest_end": "{died}"},
              "since_start": {"table": "fills", "from": "start", "entity": "patient"}},
    "dimensions": {"died": {"table": "patients", "type": "date"}, "class": {"table": "fills"},
                   "controlled": {"fact": "readings", "expr": "systolic < 140 AND diastolic < 90", "take": "last", "where": "systolic IS NOT NULL AND diastolic IS NOT NULL"},
                   "last_systolic": {"fact": "results", "expr": "value", "take": "last", "where": "code = 'sys'"},
                   "last_diastolic": {"fact": "results", "expr": "value", "take": "last", "where": "code = 'dia'"}},
    "measures": {"patients": {"fact": "patients", "agg": "count"}, "covered": {"fact": "supply", "agg": "count_distinct", "expr": "patient", "read": "each_day"},
                 "possible": {"fact": "since_start", "agg": "max", "expr": "CASE WHEN stop IS NULL OR stop > date_trunc('year', {day}) THEN date_diff('day', "
                              "greatest(start, CAST(date_trunc('year', {day}) AS DATE)), least({day}, coalesce({died}, {day}))) + 1 END"},
                 "share_covered": {"expr": "covered * 1.0 / possible"}, "is_adherent": {"expr": "CASE WHEN share_covered >= 0.8 THEN 1 ELSE 0 END"},
                 "mean_covered": {"agg": "avg", "of": "share_covered", "per": ["entity", "class"]}, "adherent": {"agg": "sum", "of": "is_adherent", "per": ["entity", "class"]}},
}
YEAR = ["2020-01-01", "2020-12-31"]


@pytest.fixture(scope="module")
def engine():
    con = duckdb.connect()
    con.execute(ROWS)
    yield Engine(build(MODEL), con=con)
    con.close()


def test_a_share_of_days_covered_per_patient_and_class(engine):
    """2020 has 366 days. Statins: ann 10 days of January and 31 of December, of 366; bob 10 of 10, from his first fill; cid 2 of 2 (the fills he ended in
    2019 do not count, else 2 of 366). RAS: bob 12, 13 and 14 December of 20 days, the 13th once (added up by fills 4); dan all 10 days of his life."""
    got = engine.run({"measures": ["mean_covered", "adherent"], "by": ["class"], "period": YEAR, "as_of": "2021-06-30"}).rows
    assert [(k, pytest.approx(v), n) for k, v, n in got] == [("ras", (3 / 20 + 1) / 2, 1), ("statins", (41 / 366 + 1 + 1) / 3, 2)]


def test_the_last_reading_of_a_year_is_one_row(engine):
    """ann's last whole reading is that of March, 150 over 85: not controlled (her systolic of September stands without a diastolic; the last value of
    each code apart gives 130 over 85, controlled). bob 120 over 80 (that of 2021 is out of the window). cid 135 over 95: not. dan has none."""
    define = {"was_controlled": {"of": "controlled", "period": YEAR}, "s": {"of": "last_systolic", "period": YEAR}, "d": {"of": "last_diastolic", "period": YEAR},
              "in_control": {"of": "patients", "filters": {"was_controlled": [True]}}, "measured": {"of": "patients", "filters": {"was_controlled": {"empty": False}}},
              "apart": {"of": "patients", "filters": {"s": {"lt": 140}, "d": {"lt": 90}}}}
    assert engine.run({"measures": ["measured", "in_control", "apart"], "define": define, "as_of": "2021-06-30"}).rows == ((3, 1, 2),)
