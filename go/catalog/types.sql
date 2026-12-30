SELECT n.nspname AS "Schema", t.typname AS "Name",
       pg_catalog.format_type(t.oid, NULL) AS "Type"
--+  , pg_catalog.obj_description(t.oid, 'pg_type') AS "Description"
FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
WHERE t.typcategory <> 'A' AND (t.typrelid = 0 OR t.typrelid IN
       (SELECT oid FROM pg_catalog.pg_class WHERE relkind = 'c'))
  AND (CASE WHEN $2::text = '' THEN pg_catalog.pg_type_is_visible(t.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE t.typname LIKE $1 END)
ORDER BY 1, 2
