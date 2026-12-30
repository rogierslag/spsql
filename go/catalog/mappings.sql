SELECT srvname AS "Server", usename AS "User"
--+  , umid AS "Mapping OID"
FROM pg_catalog.pg_user_mappings
WHERE (CASE WHEN $1::text = '' THEN true ELSE srvname LIKE $1 END)
ORDER BY 1, 2
