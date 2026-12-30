SELECT n.nspname AS "Schema", t.dictname AS "Name",
       t.dicttemplate AS "Template OID"
--+  , pg_catalog.obj_description(t.oid, 'pg_ts_dict') AS "Description"
FROM pg_catalog.pg_ts_dict t JOIN pg_catalog.pg_namespace n ON n.oid = t.dictnamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_ts_dict_is_visible(t.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN true ELSE t.dictname LIKE $1 END)
ORDER BY 1, 2
