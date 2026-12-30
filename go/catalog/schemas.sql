SELECT nspname AS "Name", pg_catalog.pg_get_userbyid(nspowner) AS "Owner"
--+  , nspacl AS "Access privileges", pg_catalog.obj_description(oid, 'pg_namespace') AS "Description"
FROM pg_catalog.pg_namespace
WHERE CASE WHEN $1::text = '' THEN nspname !~ '^pg_' AND nspname <> 'information_schema' ELSE nspname LIKE $1 END
ORDER BY 1
