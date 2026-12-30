SELECT pg_catalog.pg_get_userbyid(a.defaclrole) AS "Owner", n.nspname AS "Schema",
       a.defaclobjtype AS "Type", a.defaclacl AS "Privileges"
FROM pg_catalog.pg_default_acl a LEFT JOIN pg_catalog.pg_namespace n ON n.oid = a.defaclnamespace
WHERE (CASE WHEN $1::text = '' THEN true ELSE pg_catalog.pg_get_userbyid(a.defaclrole) LIKE $1 END)
ORDER BY 1, 2, 3
