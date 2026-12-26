-- One fiscal year's expense budget (FY2026) as each publication saw it (dollars -> billions).
-- A publication labelled 2026 holds FY2026 in the plan column; one labelled 2027 holds FY2026 in the adopted and modified columns.
with e as (
    select publication_date, fiscal_year, adopted_budget_amount as a, current_modified_budget_amount as m, financial_plan_amount as f
    from read_parquet('{data}/expense_budget.parquet')
    where fiscal_year in (2026, 2027)
)
select publication_date,
       case when fiscal_year = 2027 then 'modified budget'
            when month(publication_date) = 6 then 'adopted budget'
            else 'financial plan before adoption' end as version,
       round(sum(case when fiscal_year = 2026 then f else m end) / 1e9, 3) as fy2026_bn,
       round(sum(m - a) filter (where fiscal_year = 2027) / 1e9, 3) as change_from_adopted_bn
from e
group by publication_date, fiscal_year
order by publication_date
