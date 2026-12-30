SELECT n.nspname AS "Schema", c.collname AS "Name",
       c.collprovider AS "Provider", c.collcollate AS "Collate"
--+  , c.collisdeterministic AS "Deterministic"
FROM pg_catalog.pg_collation c JOIN pg_catalog.pg_namespace n ON n.oid = c.collnamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_collation_is_visible(c.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE c.collname LIKE $1 END)
ORDER BY 1, 2
