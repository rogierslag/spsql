SELECT n.nspname AS "Schema", p.proname AS "Name",
       pg_catalog.pg_get_function_result(p.oid) AS "Result",
       pg_catalog.pg_get_function_arguments(p.oid) AS "Arguments",
       CASE p.prokind WHEN 'a' THEN 'aggregate' WHEN 'p' THEN 'procedure'
            WHEN 'w' THEN 'window' ELSE 'function' END AS "Type"
--+  , pg_catalog.pg_get_userbyid(p.proowner) AS "Owner"
--+  , pg_catalog.obj_description(p.oid, 'pg_proc') AS "Description"
FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_function_is_visible(p.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE p.proname LIKE $1 END)
  AND ($3::text = '' OR pg_catalog.strpos($3, CASE WHEN p.prokind = 'f' AND p.prorettype = 'pg_catalog.trigger'::regtype
       THEN 't' WHEN p.prokind = 'f' THEN 'n' ELSE p.prokind::text END) > 0)
ORDER BY 1, 2, 4
