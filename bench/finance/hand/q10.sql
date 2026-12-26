-- Year-to-date spending split into personal service and other than personal service, by agency, latest statement (millions)
with o as (
    select agen, act, plan from read_parquet('{data}/fps_obligation.parquet')
    where curr_ytd = 'Year-to-Date' and pub_dt = (select max(pub_dt) from read_parquet('{data}/fps_obligation.parquet'))
),
p as (
    select agen, act, plan from read_parquet('{data}/fps_personal_service.parquet')
    where curr_ytd = 'Year-to-Date' and pub_dt = (select max(pub_dt) from read_parquet('{data}/fps_personal_service.parquet'))
)
select o.agen as agency, o.act as total_actual, p.act as ps_actual, o.act - p.act as otps_actual,
       round(100.0 * p.act / nullif(o.act, 0), 1) as ps_share_pct,
       p.plan - p.act as ps_under_plan, (o.plan - p.plan) - (o.act - p.act) as otps_under_plan
from o join p using (agen)
order by total_actual desc, agency
