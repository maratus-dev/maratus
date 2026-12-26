"""The plausible wrong answers that questions.md puts numbers on: wrong.py DATA_DIR [qNN ...]."""

import sys

from hand import connect, data_path

A = "read_parquet('{data}/flights_2024.parquet')"
HM = "(CAST(substr({0}, 1, 2) AS INT) * 60 + CAST(substr({0}, 3, 2) AS INT))"
DEP, ARR = HM.format("CRSDepTime"), HM.format("CRSArrTime")

WRONG = {
    "q01": "SELECT Marketing_Airline_Network, round(avg(1 - ArrDel15), 4) AS ontime_of_arrived FROM {a} WHERE FlightDate = DATE '2024-07-16' GROUP BY 1 ORDER BY 1",
    "q02": "SELECT Dest, round(count(*) FILTER (WHERE Cancelled = 1 OR ArrDel15 = 1) / count(*), 4) r, count(*) FROM {a} WHERE FlightDate = DATE '2024-07-16' GROUP BY 1 HAVING count(*) >= 100 ORDER BY r DESC, 1 LIMIT 10",
    "q03": "SELECT Marketing_Airline_Network, count(*) FILTER (WHERE Cancelled = 1) c, count(*) FILTER (WHERE CancellationCode = 'A') a, round(count(*) FILTER (WHERE Cancelled = 1) / count(*), 4) FROM {a} WHERE FlightDate BETWEEN DATE '2024-07-15' AND DATE '2024-07-21' GROUP BY 1 ORDER BY c DESC",
    "q04": "SELECT count(*) FILTER (WHERE DepDelay >= 180) AS by_departure, count(*) FILTER (WHERE ArrDelay >= 180) AS by_arrival, count(*) FILTER (WHERE ArrTime < CRSArrTime AND ArrDelay > 0) AS clock_wrapped, count(*) FILTER (WHERE ArrTime < DepTime) AS arr_before_dep_clock FROM {a} WHERE FlightDate = DATE '2024-07-16'",
    "q05": "WITH l AS (SELECT Origin, DepDelay, row_number() OVER (PARTITION BY Tail_Number, Origin ORDER BY CRSDepTime) n FROM {a} WHERE FlightDate = DATE '2024-07-16' AND Cancelled = 0 AND Tail_Number <> '') SELECT Origin, count(*), round(count(*) FILTER (WHERE DepDelay <= 0) / count(*), 4) FROM l WHERE n = 1 AND Origin IN ('ATL','CLT','DEN','DFW','ORD') GROUP BY 1 ORDER BY 1",
    "q06": "SELECT Marketing_Airline_Network, round(avg(1 - ArrDel15), 4) r FROM {a} GROUP BY 1 ORDER BY r DESC",
    "q07": "SELECT Operating_Airline, count(*), round(count(*) FILTER (WHERE ArrDel15 = 0) / count(*), 4), count(DISTINCT Marketing_Airline_Network) FROM {a} WHERE Operating_Airline IN ('OO','YX') GROUP BY 1 ORDER BY 1",
    "q08": "SELECT Dest, round(count(*) FILTER (WHERE WeatherDelay > 0) / count(CarrierDelay), 4) weather_share_of_flights, round(count(*) FILTER (WHERE NASDelay > 0) / count(CarrierDelay), 4) nas_share_of_flights, round(count(*) FILTER (WHERE LateAircraftDelay > 0) / count(CarrierDelay), 4) late_share_of_flights FROM {a} WHERE Month IN (6,7,8) AND Dest IN ('DFW','ORD') GROUP BY 1 ORDER BY 1",
    "q09": "SELECT Month, round(count(*) FILTER (WHERE ArrDel15 = 0) / count(ArrDel15), 4) FROM {a} WHERE Month IN (1, 7) GROUP BY 1 ORDER BY 1",
    "q10": "SELECT least(Origin, Dest), greatest(Origin, Dest), count(*) n FROM {a} GROUP BY 1, 2 ORDER BY n DESC, 1 LIMIT 5",
    "q11": "WITH f AS (SELECT Marketing_Airline_Network n, Flight_Number_Marketing_Airline f, Origin, Dest, count(*) ops, count(*) FILTER (WHERE ArrDelay > 30) late FROM {a} GROUP BY n, f, Origin, Dest, Month) SELECT 'late only, no cancellations', count(*) FILTER (WHERE ops >= 10 AND late > ops / 2.0) FROM f UNION ALL SELECT 'year as one period', count(*) FILTER (WHERE bad > ops / 2.0 AND ops >= 120) FROM (SELECT count(*) ops, count(*) FILTER (WHERE Cancelled = 1 OR ArrDelay > 30) bad FROM {a} GROUP BY Marketing_Airline_Network, Flight_Number_Marketing_Airline, Origin, Dest)",
    "q12": "SELECT round(sum(CRSElapsedTime) / 60) AS scheduled_incl_cancelled, round(sum(ActualElapsedTime) / 60) AS actual, round(sum(AirTime) / 60) AS airtime FROM {a}",
    "q13": "SELECT Dest, round(avg(TaxiOut), 2) FROM {a} WHERE Month = 6 AND Dest IN ('ORD','ATL','PHX') GROUP BY 1 ORDER BY 1",
    "q14": "SELECT CAST(substr(DepTime, 1, 2) AS INT) % 24 h, count(*), round(avg(DepDel15), 4) FROM {a} WHERE Cancelled = 0 AND DepTime IS NOT NULL GROUP BY 1 HAVING h IN (0, 1, 6, 23) ORDER BY 1",
    "q15": "WITH l AS (SELECT Operating_Airline c, Origin, Dest, {dep} d, {arr} a, lag(Dest) OVER w pd, lag({arr}) OVER w pa FROM {a} WHERE Month = 7 AND Cancelled = 0 AND Tail_Number <> '' WINDOW w AS (PARTITION BY Tail_Number ORDER BY FlightDate, CRSDepTime)) SELECT c, median((d - pa + 1440) % 1440), avg((d - pa + 1440) % 1440) FROM l WHERE pd = Origin AND c IN ('WN','DL','UA') GROUP BY 1 ORDER BY 1",
    "q16": "SELECT least(n, 7), round(avg(DepDel15), 4) FROM (SELECT DepDel15, row_number() OVER (PARTITION BY Flight_Number_Marketing_Airline, Marketing_Airline_Network, FlightDate ORDER BY CRSDepTime) n FROM {a} WHERE Quarter = 3 AND Cancelled = 0) GROUP BY 1 ORDER BY 1",
    "q17": "WITH f AS (SELECT DayofMonth d, Origin, Dest, Cancelled, Diverted, ArrDel15, {dep} dm, {arr} am FROM {a} WHERE Month = 7 AND Marketing_Airline_Network = 'DL' AND (Origin = 'ATL' OR Dest = 'ATL')) SELECT i.d BETWEEN 19 AND 24 AS outage, round(avg(CASE WHEN i.ArrDel15 = 1 THEN 1 ELSE 0 END), 4) AS inbound_late_rate FROM f i JOIN f o ON o.Origin = 'ATL' AND o.d = i.d AND o.Dest <> i.Origin AND o.dm - i.am BETWEEN 40 AND 180 WHERE i.Dest = 'ATL' GROUP BY 1 ORDER BY 1",
    "q18": "SELECT round(count(*) FILTER (WHERE CancellationCode = 'B') / count(*), 4) AS weather_share_of_cancellations, count(DISTINCT FlightDate) FILTER (WHERE CancellationCode = 'B') AS days_with_a_weather_cancellation FROM {a} WHERE Cancelled = 1",
    "q19": "SELECT Operating_Airline c, round(sum(({arr} - {dep} + 1440) % 1440) / 60.0 / count(DISTINCT (Tail_Number, FlightDate)), 2) AS by_local_clocks, round(sum(ActualElapsedTime) / 60.0 / count(DISTINCT Tail_Number) / 31, 2) AS per_calendar_day, round(sum(AirTime) / 60.0 / count(DISTINCT (Tail_Number, FlightDate)), 2) AS airtime_only FROM {a} WHERE Month = 7 AND Cancelled = 0 AND Diverted = 0 AND Tail_Number <> '' AND Operating_Airline IN ('AS','HA','DL','UA','WN') GROUP BY 1 ORDER BY 1",
    "q20": "SELECT Operating_Airline, count(*) FILTER (WHERE Cancelled = 1) FROM {a} WHERE FlightDate BETWEEN DATE '2024-07-19' AND DATE '2024-07-24' AND Operating_Airline IN ('DL','UA','OO','9E') GROUP BY 1 ORDER BY 1",
}


def main() -> None:
    data = data_path(sys.argv[1])
    for name in sys.argv[2:] or list(WRONG):
        sql = WRONG[name].replace("{a}", A).replace("{dep}", DEP).replace("{arr}", ARR).replace("{data}", data)
        con = connect()
        print("==", name)
        for row in con.execute(sql).fetchall():
            print(" | ".join(str(v) for v in row))
        con.close()


if __name__ == "__main__":
    main()
