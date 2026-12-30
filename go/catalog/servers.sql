SELECT s.srvname AS "Name", pg_catalog.pg_get_userbyid(s.srvowner) AS "Owner", w.fdwname AS "Wrapper"
--+  , s.srvacl AS "Privileges"
FROM pg_catalog.pg_foreign_server s JOIN pg_catalog.pg_foreign_data_wrapper w ON w.oid = s.srvfdw
WHERE (CASE WHEN $1::text = '' THEN true ELSE s.srvname LIKE $1 END)
ORDER BY 1
