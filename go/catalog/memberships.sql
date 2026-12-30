SELECT member.rolname AS "Role", granted.rolname AS "Member of", m.admin_option AS "Admin"
--+  , pg_catalog.pg_get_userbyid(m.grantor) AS "Grantor"
FROM pg_catalog.pg_auth_members m
JOIN pg_catalog.pg_roles member ON member.oid = m.member
JOIN pg_catalog.pg_roles granted ON granted.oid = m.roleid
WHERE (CASE WHEN $1::text = '' THEN member.rolname !~ '^pg_' ELSE member.rolname LIKE $1 END)
ORDER BY 1, 2
