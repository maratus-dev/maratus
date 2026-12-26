-- The time zone of each airport of the flights: by its state, and by its code where a state has two. The published tables have none.
-- check.py makes the view `airports` of it; tested against the schedule: the two clocks and the elapsed time of every flight agree with it.
SELECT code, CASE
    WHEN code = 'ADK' THEN 'America/Adak'
    WHEN code IN ('ECP', 'PNS', 'VPS', 'EVV', 'OWB', 'BNA', 'MEM') THEN 'America/Chicago'
    WHEN code = 'IMT' THEN 'America/Menominee'
    WHEN code IN ('DIK', 'BFF', 'RAP', 'ELP') THEN 'America/Denver'
    WHEN code = 'LWS' THEN 'America/Los_Angeles'
    WHEN code = 'PPG' THEN 'Pacific/Pago_Pago'
    WHEN state = 'AK' THEN 'America/Anchorage'
    WHEN state = 'HI' THEN 'Pacific/Honolulu'
    WHEN state = 'TT' THEN 'Pacific/Guam'
    WHEN state = 'AZ' THEN 'America/Phoenix'
    WHEN state IN ('PR', 'VI') THEN 'America/Puerto_Rico'
    WHEN state = 'ID' THEN 'America/Boise'
    WHEN state IN ('CA', 'NV', 'OR', 'WA') THEN 'America/Los_Angeles'
    WHEN state IN ('CO', 'MT', 'NM', 'UT', 'WY') THEN 'America/Denver'
    WHEN state IN ('AL', 'AR', 'IA', 'IL', 'KS', 'LA', 'MN', 'MO', 'MS', 'ND', 'NE', 'OK', 'SD', 'TX', 'WI') THEN 'America/Chicago'
    ELSE 'America/New_York' END AS tz
FROM (SELECT DISTINCT Origin AS code, OriginState AS state FROM flights_2023 UNION SELECT DISTINCT Origin, OriginState FROM flights_2024
      UNION SELECT DISTINCT Dest, DestState FROM flights_2023 UNION SELECT DISTINCT Dest, DestState FROM flights_2024)
