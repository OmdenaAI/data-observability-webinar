-- VOLUME check (volume canary)
-- A dbt test passes when this query returns ZERO rows.
-- Healthy data is ~2000 rows (one per customer). If an upstream load drops
-- or duplicates customers, the count leaves the 1500-4000 band and this
-- test fails.
with row_count as (
    select count(*) as n from {{ ref('customer_features') }}
)
select n
from row_count
where n < 1500 or n > 4000
