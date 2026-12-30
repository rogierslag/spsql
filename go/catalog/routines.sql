SELECT n.nspname AS "Schema", p.proname AS "Name",
       line.body AS "Definition"
--+  , line.num AS "Line"
--+  , pg_catalog.pg_get_function_identity_arguments(p.oid) AS "Arguments"
FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
CROSS JOIN LATERAL pg_catalog.string_to_table(
    CASE WHEN p.prokind <> 'a' THEN pg_catalog.pg_get_functiondef(p.oid) END,
    CASE WHEN $3::boolean THEN E'\n' ELSE '' END
) WITH ORDINALITY AS line(body, num)
WHERE p.prokind <> 'a'
  AND (CASE WHEN $2::text = '' THEN pg_catalog.pg_function_is_visible(p.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE p.proname LIKE $1 END)
ORDER BY 1, 2, p.oid, line.num
