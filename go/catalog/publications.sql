SELECT pubname AS "Name", pg_catalog.pg_get_userbyid(pubowner) AS "Owner", puballtables AS "All tables"
--+  , pubinsert AS "Insert", pubupdate AS "Update", pubdelete AS "Delete", pubtruncate AS "Truncate"
FROM pg_catalog.pg_publication
WHERE (CASE WHEN $1::text = '' THEN true ELSE pubname LIKE $1 END)
ORDER BY 1
