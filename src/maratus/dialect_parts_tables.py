"""Each database's parts of dates in its own SQL, by hand from its documentation (dialect_parts.py reads them). Every text gives DuckDB's number:
a week is ISO's, a second is whole, the microseconds hold the seconds of the minute, a time without a zone is read by its clock whatever zone the session is in."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from .dialect_parts import Part, PartTable, Unit

DAYS = "'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'"
MONTHS = "'January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'"
PERIODS: dict[Unit, str | None] = dict.fromkeys(("day", "week", "month", "quarter", "year"))        # as sqlglot and the dialect write them
CALENDAR: dict[Unit, str | None] = dict.fromkeys(("day", "month", "quarter", "year"))


def _each(units: tuple[Unit, ...], text: str) -> Mapping[Unit, str]:
    return {u: text.replace("{UNIT}", u.upper()) for u in units}


# EXTRACT(HOUR FROM a date) is an error, date_part('hour', a date) is 0; EXTRACT's seconds have their fraction
_PG: dict[Part, str] = {
    **{u: f"EXTRACT({u.upper()} FROM {{x}})" for u in ("year", "month", "day")},
    **{u: f"CAST(EXTRACT({u.upper()} FROM {{x}}) AS BIGINT)" for u in ("quarter", "week", "isoyear", "dow", "isodow", "doy")},
    "hour": "CAST(DATE_PART('hour', {x}) AS BIGINT)", "minute": "CAST(DATE_PART('minute', {x}) AS BIGINT)",
    "second": "CAST(TRUNC(DATE_PART('second', {x})) AS BIGINT)", "microsecond": "CAST(DATE_PART('microseconds', {x}) AS BIGINT)",
    "epoch": "DATE_PART('epoch', {x})", "epoch_us": "CAST(EXTRACT(EPOCH FROM {x}) * 1000000 AS BIGINT)",
    "dayname": "TO_CHAR({x}, 'FMDay')", "monthname": "TO_CHAR({x}, 'FMMonth')",
    "last_day": "CAST(DATE_TRUNC('MONTH', {x}) + INTERVAL '1 MONTH' - INTERVAL '1 DAY' AS DATE)"}
_SECONDS: dict[Unit, str] = {"hour": " / 3600", "minute": " / 60", "second": "", "millisecond": " * 1000", "microsecond": " * 1000000"}
POSTGRES = PartTable(
    timed="CAST({x} AS TIMESTAMP)", parts=_PG, lengths=True,
    starts={**PERIODS, **dict.fromkeys(("hour", "minute", "second", "millisecond", "microsecond"))},
    # the epoch of each, without a cast: an instant's is its own, a clock's and a day's its clock's (a cast read two instants by the session's clocks, an hour off
    # over a night the clocks move)
    between={**CALENDAR, **{u: f"CAST(FLOOR(EXTRACT(EPOCH FROM {{b}}){by}) - FLOOR(EXTRACT(EPOCH FROM {{a}}){by}) AS BIGINT)" for u, by in _SECONDS.items()}},
    of_ms="(TIMESTAMP '1970-01-01 00:00:00' + {x} * INTERVAL '1 millisecond')")

# TO_CHAR is no function of DuckDB (dialect_postgres.py: _duckdb_names)
_MICROSECONDS: dict[Unit, str] = {"hour": "3600000000", "minute": "60000000", "second": "1000000", "millisecond": "1000"}
PG_DUCKDB = replace(POSTGRES, parts={**_PG, "epoch_ms": "EPOCH_MS({x})", "dayname": "STRFTIME({x}, '%A')", "monthname": "STRFTIME({x}, '%B')"}, between={
    **CALENDAR, "microsecond": "(EPOCH_US({b}) - EPOCH_US({a}))",         # its EXTRACT(EPOCH ...) is a double, a microsecond off
    **{u: f"CAST(FLOOR(CAST(EPOCH_US({{b}}) AS DOUBLE PRECISION) / {n}) - FLOOR(CAST(EPOCH_US({{a}}) AS DOUBLE PRECISION) / {n}) AS BIGINT)" for u, n in _MICROSECONDS.items()}})

# toHour and its kin take a time, no day; toLastDayOfMonth and dateTrunc by hours give a type that starts in 1970; __wall: dialect_clickhouse_clock.py
CLICKHOUSE = PartTable(
    timed="toDateTime64({x}, 6)",
    parts={**{u: f"EXTRACT({u.upper()} FROM {{x}})" for u in ("year", "month", "day")},
           "quarter": "toQuarter({x})", "week": "toISOWeek({x})", "isoyear": "toISOYear({x})", "isodow": "toDayOfWeek({x})", "dow": "toDayOfWeek({x}, 2)",
           "doy": "toDayOfYear({x})", "hour": "toHour({t})", "minute": "toMinute({t})", "second": "toSecond({t})",
           "microsecond": "positiveModulo(toUnixTimestamp64Micro(__wall({x})), 60000000)", "epoch_us": "toUnixTimestamp64Micro(__wall({x}))",
           "epoch": "(toUnixTimestamp64Micro(__wall({x})) / 1000000)",
           "dayname": "dateName('weekday', {x})", "monthname": "dateName('month', {x})",
           "last_day": "addDays(addMonths(addDays(toDate32({x}), 1 - toDayOfMonth({x})), 1), -1)"},
    # by the clock the column shows (__wall): a day as a time is midnight of the server's zone otherwise
    starts={**PERIODS, **_each(("day", "hour", "minute", "second", "millisecond", "microsecond"), "dateTrunc('{UNIT}', __wall({x}))")},
    between={**CALENDAR, **_each(("hour", "minute", "second", "millisecond", "microsecond"), "dateDiff('{UNIT}', __wall({a}), __wall({b}))")},
    of_ms="fromUnixTimestamp64Milli(CAST({x} AS Nullable(Int64)), 'UTC')")

# WEEK and WEEKDAY follow the session's DATEFIRST, DATENAME its language; a DATE has no HOUR; the seconds between are an INT, full after 68 years
MSSQL = PartTable(
    timed="CAST({x} AS DATETIME2)",
    parts={"year": "DATEPART(YEAR, {x})", "quarter": "DATEPART(QUARTER, {x})", "month": "DATEPART(MONTH, {x})", "day": "DATEPART(DAY, {x})",
           "week": "DATEPART(ISO_WEEK, {x})", "doy": "DATEPART(DAYOFYEAR, {x})",
           "isoyear": "YEAR(DATEADD(DAY, 26 - DATEPART(ISO_WEEK, {x}), {x}))",             # a day in the middle of the ISO year, from any of its weeks
           "isodow": "((DATEPART(WEEKDAY, {x}) + @@DATEFIRST + 5) % 7 + 1)",
           "hour": "DATEPART(HOUR, {t})", "minute": "DATEPART(MINUTE, {t})", "second": "DATEPART(SECOND, {t})",
           "microsecond": "(CAST(DATEPART(SECOND, {t}) AS BIGINT) * 1000000 + DATEPART(MICROSECOND, {t}))",
           "epoch_us": "DATEDIFF_BIG(MICROSECOND, CAST('1970-01-01' AS DATETIME2), {x})",
           "dayname": f"CHOOSE((DATEPART(WEEKDAY, {{x}}) + @@DATEFIRST + 5) % 7 + 1, {DAYS})", "monthname": f"CHOOSE(DATEPART(MONTH, {{x}}), {MONTHS})",
           "last_day": "EOMONTH({x})"},
    starts={**PERIODS, "week": "DATETRUNC(ISO_WEEK, {x})", **_each(("hour", "minute", "second", "millisecond", "microsecond"), "DATETRUNC({UNIT}, {t})")},
    between={**CALENDAR, **dict.fromkeys(("hour", "minute")), **_each(("second", "millisecond", "microsecond"), "DATEDIFF_BIG({UNIT}, {a}, {b})")},
    of_ms="DATEADD(MILLISECOND, CAST({x} AS BIGINT) % 86400000, DATEADD(DAY, CAST({x} AS BIGINT) / 86400000, CAST('1970-01-01' AS DATETIME2)))")

# to_unixtime reads a time without a zone in the session's; date_trunc and date_diff take no hours of a date, and no microseconds at all
TRINO = PartTable(
    timed="COALESCE({x}, CAST(NULL AS TIMESTAMP(6)))",
    instant="IF(TYPEOF({x}) LIKE '%zone', CAST({x} AS TIMESTAMP(6) WITH TIME ZONE), WITH_TIMEZONE(CAST({x} AS TIMESTAMP(6)), 'UTC'))",
    instant_of_time="WITH_TIMEZONE({x}, 'UTC')",
    parts={**{u: f"EXTRACT({u.upper()} FROM {{x}})" for u in ("year", "quarter", "month", "day")},
           "week": "WEEK({x})", "isoyear": "YEAR_OF_WEEK({x})", "isodow": "DAY_OF_WEEK({x})", "doy": "DAY_OF_YEAR({x})",
           "hour": "HOUR({x})", "minute": "MINUTE({x})", "second": "SECOND({x})",
           "millisecond": "(SECOND({x}) * 1000 + MILLISECOND({x}))",
           "microsecond": "(SECOND({x}) * 1000000 + CAST(SUBSTR(CAST(CAST({x} AS TIMESTAMP(6)) AS VARCHAR), -6) AS BIGINT))",
           "epoch": "TO_UNIXTIME({u})", "epoch_us": "CAST(ROUND(TO_UNIXTIME({u}) * 1000000) AS BIGINT)",
           "dayname": f"ELEMENT_AT(ARRAY[{DAYS}], DAY_OF_WEEK({{x}}))", "monthname": f"ELEMENT_AT(ARRAY[{MONTHS}], MONTH({{x}}))",
           "last_day": "LAST_DAY_OF_MONTH({x})"},
    starts={**PERIODS, **_each(("hour", "minute", "second", "millisecond"), "DATE_TRUNC('{UNIT}', {t})"), "microsecond": "{t}"},
    between={**CALENDAR, **_each(("hour", "minute", "second", "millisecond"), "DATE_DIFF('{UNIT}', DATE_TRUNC('{UNIT}', {ta}), DATE_TRUNC('{UNIT}', {tb}))")},
    of_ms="CAST(FROM_UNIXTIME(CAST({x} AS DOUBLE) / 1000, 'UTC') AS TIMESTAMP(6))")

# EXTRACT(HOUR FROM a DATE) is an error, TO_CHAR's D follows the territory, FF is of a TIMESTAMP only; LAST_DAY keeps the time of day
_ORACLE_NUMBERS: tuple[tuple[Part, str], ...] = (("quarter", "Q"), ("week", "IW"), ("isoyear", "IYYY"), ("yearweek", "IYYYIW"), ("doy", "DDD"),
                                                 ("hour", "HH24"), ("minute", "MI"), ("second", "SS"))
_ORACLE_ENGLISH = "'NLS_DATE_LANGUAGE=ENGLISH'"
ORACLE = PartTable(
    timed="CAST({x} AS TIMESTAMP)",
    parts={**{u: f"EXTRACT({u.upper()} FROM {{x}})" for u in ("year", "month", "day")},
           **{u: f"TO_NUMBER(TO_CHAR({{x}}, '{f}'))" for u, f in _ORACLE_NUMBERS},
           "isodow": "(TRUNC({x}) - TRUNC({x}, 'IW') + 1)", "microsecond": "TO_NUMBER(TO_CHAR({t}, 'SSFF6'))",
           "epoch_us": "((TRUNC({x}) - DATE '1970-01-01') * 86400000000 + TO_NUMBER(TO_CHAR({t}, 'SSSSSFF6')))",
           "dayname": f"TO_CHAR({{x}}, 'FMDay', {_ORACLE_ENGLISH})", "monthname": f"TO_CHAR({{x}}, 'FMMonth', {_ORACLE_ENGLISH})",
           "last_day": "TRUNC(LAST_DAY({x}))"},
    # TRUNC gives a DATE, which is read back as a day (Oracle.fetch): a time here
    starts={**PERIODS, "hour": "CAST(TRUNC({x}, 'HH24') AS TIMESTAMP)", "minute": "CAST(TRUNC({x}, 'MI') AS TIMESTAMP)",
            "second": "(CAST(TRUNC({x}, 'MI') AS TIMESTAMP) + NUMTODSINTERVAL(TO_NUMBER(TO_CHAR({x}, 'SS')), 'SECOND'))",
            "millisecond": "(CAST(TRUNC({x}, 'MI') AS TIMESTAMP) + NUMTODSINTERVAL(TRUNC(TO_NUMBER(TO_CHAR({t}, 'SSFF6')) / 1000) / 1000, 'SECOND'))",
            "microsecond": "{t}"},
    between=dict.fromkeys(("day", "hour", "minute", "second")),
    of_ms="(TIMESTAMP '1970-01-01 00:00:00' + NUMTODSINTERVAL({x} / 1000, 'SECOND'))")
