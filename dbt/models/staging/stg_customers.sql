-- Light cleanup layer over the raw customer table.
select
    customer_id,
    signup_date,
    plan_type,
    monthly_charges,
    region,
    is_churned,
    loaded_at
from {{ source('raw', 'raw_customers') }}
