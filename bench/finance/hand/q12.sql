-- Budgeted full-time positions: the previous year's adopted and modified counts against the newly adopted year
with e as (
    select * from read_parquet('{data}/expense_budget.parquet')
    where publication_date = (select max(publication_date) from read_parquet('{data}/expense_budget.parquet'))
),
g as (
    select agency_number, max(agency_name) as agency, sum(adopted_budget_position) as prior_adopted,
           sum(current_modified_budget_position) as prior_modified, sum(financial_plan_position) as new_adopted
    from e group by agency_number
),
u as (
    select * from (select agency, prior_adopted, prior_modified, new_adopted from g
                   order by new_adopted desc, agency_number limit 10)
    union all
    select 'TOTAL, ALL AGENCIES', sum(prior_adopted), sum(prior_modified), sum(new_adopted) from g
)
select agency, prior_adopted, prior_modified, new_adopted, new_adopted - prior_adopted as change_vs_adopted
from u
order by agency = 'TOTAL, ALL AGENCIES', new_adopted desc, agency
