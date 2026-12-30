SELECT n.nspname AS "Schema", s.stxname AS "Name",
       s.stxrelid::regclass AS "Table", s.stxkind AS "Kinds"
--+  , pg_catalog.pg_get_statisticsobjdef(s.oid) AS "Definition"
FROM pg_catalog.pg_statistic_ext s JOIN pg_catalog.pg_namespace n ON n.oid = s.stxnamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_statistics_obj_is_visible(s.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN true ELSE s.stxname LIKE $1 END)
ORDER BY 1, 2
