SELECT n.nspname AS "Schema", t.typname AS "Name",
       pg_catalog.format_type(t.typbasetype, t.typtypmod) AS "Base type", t.typnotnull AS "Not null"
--+  , t.typdefault AS "Default"
FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
WHERE t.typtype = 'd'
  AND (CASE WHEN $2::text = '' THEN pg_catalog.pg_type_is_visible(t.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE t.typname LIKE $1 END)
ORDER BY 1, 2
