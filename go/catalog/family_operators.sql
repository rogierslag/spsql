SELECT a.amname AS "Method", f.opfname AS "Family",
       o.amopopr::regoperator AS "Operator", o.amopstrategy AS "Strategy"
--+  , o.amoppurpose AS "Purpose"
FROM pg_catalog.pg_amop o JOIN pg_catalog.pg_opfamily f ON f.oid = o.amopfamily
JOIN pg_catalog.pg_am a ON a.oid = f.opfmethod
WHERE (CASE WHEN $1::text = '' THEN true ELSE a.amname LIKE $1 END)
ORDER BY 1, 2, 3
