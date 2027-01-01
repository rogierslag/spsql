SELECT a.pid AS blocked_pid, blocker.pid AS blocking_pid,
       a.datname AS database, a.usename AS blocked_role, a.wait_event,
       pg_catalog.clock_timestamp() - a.query_start AS query_duration,
       b.usename AS blocking_role, b.state AS blocking_state
FROM pg_catalog.pg_stat_activity a
CROSS JOIN LATERAL pg_catalog.unnest(pg_catalog.pg_blocking_pids(a.pid)) AS blocker(pid)
LEFT JOIN pg_catalog.pg_stat_activity b ON b.pid = blocker.pid
WHERE a.pid <> pg_catalog.pg_backend_pid()
ORDER BY a.query_start, a.pid, blocker.pid
