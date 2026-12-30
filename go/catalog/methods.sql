SELECT amname AS "Name", CASE amtype WHEN 'i' THEN 'index' ELSE 'table' END AS "Type"
--+  , amhandler AS "Handler"
FROM pg_catalog.pg_am
WHERE (CASE WHEN $1::text = '' THEN true ELSE amname LIKE $1 END)
ORDER BY 1
