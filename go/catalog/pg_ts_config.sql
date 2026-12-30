SELECT n.nspname AS "Schema", t.cfgname AS "Name",
       t.cfgparser AS "Parser OID"
--+  , pg_catalog.obj_description(t.oid, 'pg_ts_config') AS "Description"
FROM pg_catalog.pg_ts_config t JOIN pg_catalog.pg_namespace n ON n.oid = t.cfgnamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_ts_config_is_visible(t.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN true ELSE t.cfgname LIKE $1 END)
ORDER BY 1, 2
