WITH od AS (
    SELECT PULocationID AS loc, -1 AS signed_trips
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    UNION ALL
    SELECT DOLocationID AS loc, 1 AS signed_trips
    FROM read_parquet('{data}/fhvhv_trips.parquet')
),
nyc_zones AS (
    SELECT LocationID, Zone
    FROM read_parquet('{data}/taxi_zone.parquet')
    WHERE Borough IN ('Manhattan', 'Bronx', 'Brooklyn', 'Queens', 'Staten Island')
),
net AS (
    SELECT od.loc, sum(od.signed_trips) AS net_trips
    FROM od
    JOIN nyc_zones z ON z.LocationID = od.loc
    GROUP BY 1
),
ranked AS (
    SELECT n.loc,
           z.Zone AS zone,
           n.net_trips,
           row_number() OVER (ORDER BY n.net_trips DESC, n.loc) AS rn_desc,
           row_number() OVER (ORDER BY n.net_trips ASC, n.loc) AS rn_asc
    FROM net n
    JOIN nyc_zones z ON z.LocationID = n.loc
)
SELECT CASE WHEN rn_desc = 1 THEN 'largest net inflow' ELSE 'largest net outflow' END AS finding,
       loc AS location_id,
       zone,
       net_trips
FROM ranked
WHERE rn_desc = 1 OR rn_asc = 1
ORDER BY net_trips DESC
