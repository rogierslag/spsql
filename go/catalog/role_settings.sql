SELECT r.rolname AS "Role", d.datname AS "Database",
       pg_catalog.split_part(item, '=', 1) AS "Setting"
FROM pg_catalog.pg_db_role_setting s
LEFT JOIN pg_catalog.pg_roles r ON r.oid = s.setrole
LEFT JOIN pg_catalog.pg_database d ON d.oid = s.setdatabase
CROSS JOIN LATERAL pg_catalog.unnest(s.setconfig) item
WHERE (CASE WHEN $1::text = '' THEN true ELSE r.rolname LIKE $1 END)
ORDER BY 1, 2, 3
