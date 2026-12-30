SELECT spcname AS "Name", pg_catalog.pg_get_userbyid(spcowner) AS "Owner",
       pg_catalog.pg_tablespace_location(oid) AS "Location"
--+  , spcacl AS "Privileges"
FROM pg_catalog.pg_tablespace
WHERE (CASE WHEN $1::text = '' THEN true ELSE spcname LIKE $1 END)
ORDER BY 1
