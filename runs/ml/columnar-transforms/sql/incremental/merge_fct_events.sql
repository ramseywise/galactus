-- Incremental model: upsert the new arrivals (view `new_rows`, one row per event_id, latest
-- batch wins) into fct_events. A matched row is rewritten only when a tracked column differs
-- (IS DISTINCT FROM is NULL-safe), so replaying a batch changes nothing.
MERGE INTO fct_events t
USING new_rows s
ON t.event_id = s.event_id
WHEN MATCHED AND (
       t.event_ts IS DISTINCT FROM s.event_ts
    OR t.amt      IS DISTINCT FROM s.amt
    OR t.kind     IS DISTINCT FROM s.kind
) THEN UPDATE SET event_ts = s.event_ts, amt = s.amt, kind = s.kind
WHEN NOT MATCHED THEN INSERT (event_id, event_ts, amt, kind)
    VALUES (s.event_id, s.event_ts, s.amt, s.kind);
