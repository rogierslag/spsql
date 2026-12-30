SELECT n.nspname AS "Schema", c.relname AS "Name", c.relacl AS "Access privileges",
       (SELECT pg_catalog.string_agg(a.attname || ': ' || a.attacl::text, ', ' ORDER BY a.attnum)
        FROM pg_catalog.pg_attribute a WHERE a.attrelid = c.oid AND a.attacl IS NOT NULL) AS "Column privileges"
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r','p','v','m','S','f')
  AND (CASE WHEN $2::text = '' THEN pg_catalog.pg_table_is_visible(c.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema')
       AND n.nspname NOT LIKE 'pg_toast%' ELSE c.relname LIKE $1 END)
ORDER BY 1, 2
