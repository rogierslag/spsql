SELECT oid AS "ID", pg_catalog.pg_get_userbyid(lomowner) AS "Owner",
       pg_catalog.obj_description(oid, 'pg_largeobject') AS "Description"
--+  , lomacl AS "Privileges"
FROM pg_catalog.pg_largeobject_metadata
WHERE (CASE WHEN $1::text = '' THEN true ELSE oid::text LIKE $1 END)
ORDER BY 1
