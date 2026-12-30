SELECT a.amname AS "Method", f.opfname AS "Family"
--+  , pg_catalog.pg_get_userbyid(f.opfowner) AS "Owner"
FROM pg_catalog.pg_opfamily f JOIN pg_catalog.pg_am a ON a.oid = f.opfmethod
WHERE (CASE WHEN $1::text = '' THEN true ELSE a.amname LIKE $1 END)
ORDER BY 1, 2
