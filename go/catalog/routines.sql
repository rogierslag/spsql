SELECT n.nspname AS "Schema", p.proname AS "Name",
       pg_catalog.pg_get_functiondef(p.oid) AS "Definition"
--+  , pg_catalog.pg_get_function_identity_arguments(p.oid) AS "Arguments"
FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
WHERE p.prokind <> 'a'
  AND (CASE WHEN $2::text = '' THEN pg_catalog.pg_function_is_visible(p.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE p.proname LIKE $1 END)
ORDER BY 1, 2
