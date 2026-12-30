SELECT datname AS "Name", pg_catalog.pg_get_userbyid(datdba) AS "Owner",
       pg_catalog.pg_encoding_to_char(encoding) AS "Encoding", datcollate AS "Collate",
       datctype AS "Ctype", datacl AS "Access privileges"
--+  , CASE WHEN pg_catalog.has_database_privilege(oid, 'CONNECT') THEN pg_catalog.pg_size_pretty(pg_catalog.pg_database_size(oid)) END AS "Size"
--+  , pg_catalog.shobj_description(oid, 'pg_database') AS "Description"
FROM pg_catalog.pg_database
WHERE $1::text = '' OR datname LIKE $1
ORDER BY 1
