SELECT n.nspname AS "Schema", t.tmplname AS "Name",
       t.tmpllexize::regproc AS "Lexize"
--+  , pg_catalog.obj_description(t.oid, 'pg_ts_template') AS "Description"
FROM pg_catalog.pg_ts_template t JOIN pg_catalog.pg_namespace n ON n.oid = t.tmplnamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_ts_template_is_visible(t.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN true ELSE t.tmplname LIKE $1 END)
ORDER BY 1, 2
