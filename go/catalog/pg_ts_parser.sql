SELECT n.nspname AS "Schema", t.prsname AS "Name",
       t.prsstart::regproc AS "Start"
--+  , pg_catalog.obj_description(t.oid, 'pg_ts_parser') AS "Description"
FROM pg_catalog.pg_ts_parser t JOIN pg_catalog.pg_namespace n ON n.oid = t.prsnamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_ts_parser_is_visible(t.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN true ELSE t.prsname LIKE $1 END)
ORDER BY 1, 2
