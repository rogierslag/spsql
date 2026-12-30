SELECT n.nspname AS "Schema", c.relname AS "Name",
       CASE c.relkind WHEN 'p' THEN 'partitioned table' ELSE 'partitioned index' END AS "Type",
       i.inhparent::regclass AS "Parent"
--+  , pg_catalog.obj_description(c.oid, 'pg_class') AS "Description"
--+  , (SELECT pg_catalog.pg_size_pretty(sum(pg_catalog.pg_relation_size(p.relid)))
--+     FROM pg_catalog.pg_partition_tree(c.oid) p WHERE p.isleaf) AS "Total leaf size"
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_catalog.pg_inherits i ON i.inhrelid = c.oid
WHERE c.relkind IN ('p', 'I')
  AND ($3::text !~ '[ti]' OR CASE c.relkind WHEN 'p' THEN $3 LIKE '%t%' ELSE $3 LIKE '%i%' END)
  AND (NOT c.relispartition OR $3 LIKE '%n%' OR $1::text <> '')
  AND (CASE WHEN $2::text = '' THEN pg_catalog.pg_table_is_visible(c.oid) ELSE n.nspname LIKE $2 END)
  AND ($1 = '' OR c.relname LIKE $1)
ORDER BY 1, 2
