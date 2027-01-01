WITH sizes AS (
    SELECT schemaname, relname, 'table' AS kind, pg_catalog.pg_table_size(relid) AS bytes
    FROM pg_catalog.pg_stat_user_tables
    UNION ALL
    SELECT schemaname, indexrelname, 'index', pg_catalog.pg_relation_size(indexrelid)
    FROM pg_catalog.pg_stat_user_indexes
)
SELECT schemaname AS schema, relname AS name, kind, pg_catalog.pg_size_pretty(bytes) AS size, bytes
FROM sizes
WHERE bytes IS NOT NULL
ORDER BY bytes DESC, schemaname, relname
LIMIT 20
