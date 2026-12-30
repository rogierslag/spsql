SELECT n.nspname AS "Schema", c.relname AS "Name", s.srvname AS "Server"
--+  , pg_catalog.pg_get_userbyid(c.relowner) AS "Owner"
FROM pg_catalog.pg_foreign_table t JOIN pg_catalog.pg_class c ON c.oid = t.ftrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_foreign_server s ON s.oid = t.ftserver
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_table_is_visible(c.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN true ELSE c.relname LIKE $1 END)
ORDER BY 1, 2
