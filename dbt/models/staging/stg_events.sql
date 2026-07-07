-- Light cleanup layer over the raw events table.
select
    event_id,
    customer_id,
    event_date,
    event_type,
    session_minutes,
    sentiment,
    loaded_at
from {{ source('raw', 'raw_events') }}
