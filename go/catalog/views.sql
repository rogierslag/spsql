SELECT n.nspname AS "Schema", c.relname AS "Name",
       line.body AS "Definition"
--+  , line.num AS "Line"
--+  , pg_catalog.pg_get_userbyid(c.relowner) AS "Owner"
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN LATERAL pg_catalog.string_to_table(
    pg_catalog.pg_get_viewdef(c.oid, true),
    CASE WHEN $3::boolean THEN E'\n' ELSE '' END
) WITH ORDINALITY AS line(body, num)
WHERE c.relkind IN ('v', 'm')
  AND (CASE WHEN $2::text = '' THEN pg_catalog.pg_table_is_visible(c.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE c.relname LIKE $1 END)
ORDER BY 1, 2, c.oid, line.num
