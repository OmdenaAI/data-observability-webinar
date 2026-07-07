-- customer_features: one row per customer, ready for the churn model.
-- Joins the customer dimension with activity aggregated over the last 30 days.

with customers as (
    select * from {{ ref('stg_customers') }}
),

events as (
    select * from {{ ref('stg_events') }}
),

activity as (
    select
        customer_id,

        count(*) filter (
            where event_type = 'login'
              and event_date >= current_date - 30
        ) as num_logins_30d,

        count(*) filter (
            where event_type = 'support_ticket'
              and event_date >= current_date - 30
        ) as num_support_tickets_30d,

        -- average session length across logins + feature use.
        -- left intentionally NOT coalesced: if an upstream change makes
        -- session_minutes arrive empty, this becomes NULL and the
        -- not_null test on it fires. That is the schema/contract canary.
        avg(session_minutes) filter (
            where event_type in ('login', 'feature_use')
              and event_date >= current_date - 30
        ) as avg_session_minutes,

        -- "model-derived" feature: average support sentiment.
        -- coalesced to 0 (neutral) so customers with no tickets still get a value.
        avg(sentiment) filter (
            where event_type = 'support_ticket'
              and event_date >= current_date - 30
        ) as support_sentiment
    from events
    group by customer_id
)

select
    c.customer_id,
    date_diff('day', c.signup_date, current_date) as tenure_days,
    c.plan_type,
    c.monthly_charges,
    coalesce(a.num_logins_30d, 0) as num_logins_30d,
    coalesce(a.num_support_tickets_30d, 0) as num_support_tickets_30d,
    a.avg_session_minutes,
    coalesce(a.support_sentiment, 0.0) as support_sentiment,
    c.is_churned as churned
from customers c
left join activity a on c.customer_id = a.customer_id
