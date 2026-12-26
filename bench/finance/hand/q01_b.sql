-- Second way: the forecast table holds the same months as separate lines, intra-city already netted
with f as (select * from read_parquet('{data}/fps_forecast.parquet')),
p as (select max(pub_dt) as pub_dt from f)
select case when mon = 'August' then 'Current' else 'July' end as period, sum(amt) as actual
from f join p using (pub_dt)
where rev_exp = 'Revenues' and mon in ('July', 'August')
group by rollup (period)
order by period nulls last
