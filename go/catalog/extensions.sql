SELECT e.extname AS "Name", e.extversion AS "Version", n.nspname AS "Schema",
       pg_catalog.obj_description(e.oid, 'pg_extension') AS "Description"
--+  , (SELECT pg_catalog.string_agg(pg_catalog.pg_describe_object(d.classid, d.objid, d.objsubid), ', ' ORDER BY d.objid)
--+     FROM pg_catalog.pg_depend d WHERE d.refclassid = 'pg_catalog.pg_extension'::pg_catalog.regclass
--+       AND d.refobjid = e.oid AND d.deptype = 'e') AS "Objects"
FROM pg_catalog.pg_extension e JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
WHERE $1::text = '' OR e.extname LIKE $1
ORDER BY 1
