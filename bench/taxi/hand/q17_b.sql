WITH nyc_zones AS (
    SELECT LocationID, Zone
    FROM read_parquet('{data}/taxi_zone.parquet')
    WHERE Borough IN ('Manhattan', 'Bronx', 'Brooklyn', 'Queens', 'Staten Island')
),
pu AS (
    SELECT PULocationID AS loc, count(*) AS pickups
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    GROUP BY 1
),
drops AS (
    SELECT DOLocationID AS loc, count(*) AS dropoffs
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    GROUP BY 1
),
net AS (
    SELECT z.LocationID AS loc,
           z.Zone AS zone,
           coalesce(d.dropoffs, 0) - coalesce(p.pickups, 0) AS net_trips
    FROM nyc_zones z
    LEFT JOIN pu p ON p.loc = z.LocationID
    LEFT JOIN drops d ON d.loc = z.LocationID
),
ranked AS (
    SELECT loc,
           zone,
           net_trips,
           row_number() OVER (ORDER BY net_trips DESC, loc) AS rn_desc,
           row_number() OVER (ORDER BY net_trips ASC, loc) AS rn_asc
    FROM net
)
SELECT CASE WHEN rn_desc = 1 THEN 'largest net inflow' ELSE 'largest net outflow' END AS finding,
       loc AS location_id,
       zone,
       net_trips
FROM ranked
WHERE rn_desc = 1 OR rn_asc = 1
ORDER BY net_trips DESC
