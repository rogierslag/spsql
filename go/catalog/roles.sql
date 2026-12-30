SELECT rolname AS "Name", rolsuper AS "Superuser", rolcreatedb AS "Create DB",
       rolcreaterole AS "Create role", rolcanlogin AS "Login", rolreplication AS "Replication"
--+  , rolconnlimit AS "Connection limit", pg_catalog.shobj_description(oid, 'pg_authid') AS "Description"
FROM pg_catalog.pg_roles
WHERE CASE WHEN $1::text = '' THEN rolname !~ '^pg_' ELSE rolname LIKE $1 END
ORDER BY 1
