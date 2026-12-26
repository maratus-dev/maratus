-- From last year's adopted budget to this year's, budget code by budget code (dollars -> millions).
-- A budget code is agency + unit of appropriation + budget code; rows are summed before comparing.
with c as (
    select agency_number, unit_appropriation_number, budget_code_number,
           sum(adopted_budget_amount) as old, sum(financial_plan_amount) as new
    from read_parquet('{data}/expense_budget.parquet')
    where publication_date = (select max(publication_date) from read_parquet('{data}/expense_budget.parquet'))
    group by all
),
k as (
    select *, case when old = 0 and new = 0 then '6 zero in both'
                   when old = 0 then '1 new'
                   when new = 0 then '2 ended'
                   when new > old then '3 increased'
                   when new < old then '4 decreased'
                   else '5 unchanged' end as kind
    from c
)
select coalesce(kind, '9 TOTAL') as step, count(*) as budget_codes, round(sum(old) / 1e6, 1) as fy2026_adopted_m,
       round(sum(new) / 1e6, 1) as fy2027_adopted_m, round(sum(new - old) / 1e6, 1) as change_m
from k
group by rollup (kind)
order by step
