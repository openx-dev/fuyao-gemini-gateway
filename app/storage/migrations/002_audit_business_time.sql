-- T-023: keep the upstream business data timestamp alongside the gateway's
-- own call time so audit evidence never presents query time as market time.
ALTER TABLE audit_events ADD COLUMN business_data_time TEXT;
