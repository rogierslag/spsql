SELECT fdwname AS "Name", pg_catalog.pg_get_userbyid(fdwowner) AS "Owner", fdwhandler::regproc AS "Handler"
--+  , fdwacl AS "Privileges"
FROM pg_catalog.pg_foreign_data_wrapper
WHERE (CASE WHEN $1::text = '' THEN true ELSE fdwname LIKE $1 END)
ORDER BY 1
