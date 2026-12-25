-- Staging: rename and cast only. No filtering, so a bad source row is visible to the checks
-- that read this view instead of being hidden by it.
CREATE OR REPLACE VIEW stg_events AS
SELECT
    event_id::BIGINT   AS event_id,
    user_id::BIGINT    AS user_id,
    day::DATE          AS day,
    amt::DOUBLE        AS amt,
    lower(trim(kind))  AS kind
FROM raw_events;
