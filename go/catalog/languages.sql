SELECT lanname AS "Name", pg_catalog.pg_get_userbyid(lanowner) AS "Owner", lanpltrusted AS "Trusted"
--+  , lanacl AS "Privileges"
FROM pg_catalog.pg_language
WHERE (lanispl OR $1::text <> '')
  AND (CASE WHEN $1::text = '' THEN true ELSE lanname LIKE $1 END)
ORDER BY 1
