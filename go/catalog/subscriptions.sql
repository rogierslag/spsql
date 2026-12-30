SELECT subname AS "Name", pg_catalog.pg_get_userbyid(subowner) AS "Owner", subenabled AS "Enabled"
--+  , subpublications AS "Publications"
FROM pg_catalog.pg_subscription
WHERE subdbid = (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database())
  AND (CASE WHEN $1::text = '' THEN true ELSE subname LIKE $1 END)
ORDER BY 1
