-- Model: spend per day and kind, built on staging.
CREATE OR REPLACE VIEW model_daily_spend AS
SELECT
    day,
    kind,
    count(*)  AS n_events,
    sum(amt)  AS total_amt
FROM stg_events
GROUP BY day, kind;
