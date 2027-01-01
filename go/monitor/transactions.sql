SELECT pid, datname AS database, usename AS role, application_name, state,
       pg_catalog.clock_timestamp() - xact_start AS transaction_age,
       pg_catalog.clock_timestamp() - state_change AS state_age,
       wait_event_type, wait_event
FROM pg_catalog.pg_stat_activity
WHERE xact_start IS NOT NULL AND pid <> pg_catalog.pg_backend_pid()
ORDER BY xact_start, pid
