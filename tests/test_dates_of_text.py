"""A date the model parses from text is parsed once per distinct text on DuckDB (dialect_dates_of_text.py): the same dates, and the same error."""
from __future__ import annotations

import duckdb
import pytest

from maratus import Engine, build
from maratus.dialect import DIALECTS
from maratus.dialect_dates_of_text import parse_format, parsed_once

MODEL = {"facts": {"staff": {"table": "staff", "date": "strptime(month, '%Y%m')::DATE"}}, "measures": {"heads": {"fact": "staff", "agg": "sum", "expr": "heads"}}}


@pytest.mark.parametrize(("sql", "want"), [
    ("last_day(strptime(m, '%Y%m')::DATE)", "last_day(coalesce(try_strptime(m, '%Y%m'), strptime(m, '%Y%m'))::DATE)"),
    ("strptime(concat(y, ')'), '%Y)') < strptime (d, 'x')", "coalesce(try_strptime(concat(y, ')'), '%Y)'), strptime(concat(y, ')'), '%Y)')) < coalesce(try_strptime(d, 'x'), strptime(d, 'x'))"),
    ("try_strptime(m, '%Y')", "try_strptime(m, '%Y')"),
    ("'strptime(m, 1)' || \"strptime(\" || 'it''s strptime('", "'strptime(m, 1)' || \"strptime(\" || 'it''s strptime('"),
    ("coalesce(try_strptime(m, 'x'), strptime(m, 'x'))", "coalesce(try_strptime(m, 'x'), strptime(m, 'x'))"),
])
def test_what_is_written(sql, want):
    assert parsed_once(sql) == want


def test_the_dates_and_the_error():
    con = duckdb.connect()
    con.execute("CREATE TABLE staff AS SELECT * FROM (VALUES ('202601', 1), ('202601', 2), ('202602', 4), (NULL, 8)) v(month, heads)")
    engine = Engine(build(MODEL), con=con)
    request = {"measures": ["heads"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-03-31"}
    assert [r[1] for r in engine.run(request).rows] == [3, 4]
    con.execute("INSERT INTO staff VALUES ('2026-3', 16)")
    with pytest.raises(duckdb.Error, match="Could not parse string"):       # as DuckDB says of the model's own SQL
        engine.run(request)


WRITES = {"duckdb": "strptime(staff.x, '%d.%m.%Y')", "postgres": "TO_TIMESTAMP(staff.x, 'DD.MM.YYYY')", "pg_duckdb": "STRPTIME(staff.x, '%d.%m.%Y')",
          "clickhouse": r"parseDateTime64(replaceRegexpAll(toString(staff.x), '\\b([0-9])\\b', '0\\1'), '%d.%m.%Y', 'UTC')", "trino": "DATE_PARSE(staff.x, '%d.%m.%Y')", "oracle": "TO_TIMESTAMP(staff.x, 'DD.MM.YYYY', 'NLS_DATE_LANGUAGE=ENGLISH')", "mssql": "CONVERT(DATETIME2, staff.x, 104)"}


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_format_of_text_is_written_for_every_database(dialect: str):
    """ClickHouse and SQL Server got STR_TO_TIME, which neither has, and Trino a CAST for a TRY_CAST."""
    def sql(date: str) -> str:
        raw = {"facts": {"staff": {"table": "staff", "date": date}}, "measures": {"heads": {"fact": "staff", "agg": "count"}}}
        return Engine(build(raw), dialect=dialect).sql({"measures": ["heads"], "as_of": "2026-02-28"})
    assert WRITES[dialect] in sql("strptime(x, '%d.%m.%Y')")
    if dialect in ("duckdb", "trino", "mssql"):
        assert "TRY_CAST(staff.x AS DATE)" in sql("TRY_CAST(x AS DATE)")


def test_clickhouse_has_its_own_names_of_minutes_and_months():
    assert parse_format("%-d %B %Y %H:%M:%S, 100%%") == "%e %M %Y %H:%i:%S, 100%%"
