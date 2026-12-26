-- How good the month-end cash forecast is, by how many months ahead, FY2022-FY2026 (millions).
-- The actual of a month is the balance in the statement that first closes it; a forecast is any earlier statement of the same year.
with closed as (
    select pub_dt, fisc_yr, (month(strptime(mnth, '%B')) + 5) % 12 + 1 as through
    from (select distinct pub_dt, fisc_yr, mnth from read_parquet('{data}/fps_revenue.parquet'))
),
b as (
    select pub_dt, left(fisc_yr, 4)::int as fy,
           case when length(fisc_yr) > 4 then (month(strptime(right(fisc_yr, 3), '%b')) + 5) % 12 + 1 end as own_close,
           (month(strptime(mon, '%B')) + 5) % 12 + 1 as fm, amt as balance
    from read_parquet('{data}/fps_cash_flow.parquet')
    where dscrpt = 'Ending Balance' and mon <> 'Adjustments'
),
v as (
    -- one row per statement vintage and month; the four-month publication closes one month per vintage
    select distinct b.pub_dt, b.fy, coalesce(b.own_close, c.through) as through, b.fm, b.balance
    from b join closed c on c.pub_dt = b.pub_dt and c.fisc_yr = b.fy and (b.own_close is null or c.through = b.own_close)
    where b.fy between 2022 and 2026
),
actual as (select fy, fm, balance from v where fm = through),
e as (
    select v.fm - v.through as months_ahead, v.balance - a.balance as error
    from v join actual a using (fy, fm)
    where v.fm > v.through
)
select months_ahead, count(*) as forecasts, round(avg(abs(error))) as mean_abs_error, round(avg(error)) as mean_error,
       round(median(error)) as median_error, sum((error < 0)::int) as too_low, sum((error > 0)::int) as too_high
from e
group by months_ahead
order by months_ahead
