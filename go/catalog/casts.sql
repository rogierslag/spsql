SELECT castsource::regtype AS "Source", casttarget::regtype AS "Target", castfunc::regproc AS "Function"
--+  , castcontext AS "Context"
FROM pg_catalog.pg_cast
WHERE (CASE WHEN $1::text = '' THEN true ELSE castsource::regtype::text LIKE $1 OR casttarget::regtype::text LIKE $1 END)
ORDER BY 1, 2
