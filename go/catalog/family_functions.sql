SELECT a.amname AS "Method", f.opfname AS "Family",
       o.amproc::regprocedure AS "Function", o.amprocnum AS "Number"
--+  , o.amproclefttype::regtype AS "Left type", o.amprocrighttype::regtype AS "Right type"
FROM pg_catalog.pg_amproc o JOIN pg_catalog.pg_opfamily f ON f.oid = o.amprocfamily
JOIN pg_catalog.pg_am a ON a.oid = f.opfmethod
WHERE (CASE WHEN $1::text = '' THEN true ELSE a.amname LIKE $1 END)
ORDER BY 1, 2, 3
