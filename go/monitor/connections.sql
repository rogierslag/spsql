SELECT datname AS database, usename AS role, application_name,
       pg_catalog.count(*) AS connections,
       pg_catalog.count(*) FILTER (WHERE state = 'active') AS active,
       pg_catalog.count(*) FILTER (WHERE state LIKE 'idle in transaction%') AS idle_in_transaction
FROM pg_catalog.pg_stat_activity
WHERE backend_type = 'client backend'
GROUP BY datname, usename, application_name
ORDER BY connections DESC, datname, usename, application_name
