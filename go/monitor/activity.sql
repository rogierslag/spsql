SELECT pid, datname AS database, usename AS role, application_name,
       pg_catalog.clock_timestamp() - query_start AS duration,
       wait_event_type, wait_event, pg_catalog.left(query, 200) AS query
FROM pg_catalog.pg_stat_activity
WHERE state = 'active' AND pid <> pg_catalog.pg_backend_pid()
ORDER BY query_start, pid
