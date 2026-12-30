SELECT n.nspname AS "Schema", o.oprname AS "Name",
       o.oprleft::regtype AS "Left", o.oprright::regtype AS "Right", o.oprresult::regtype AS "Result"
--+  , o.oprcode AS "Function"
FROM pg_catalog.pg_operator o JOIN pg_catalog.pg_namespace n ON n.oid = o.oprnamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_operator_is_visible(o.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE o.oprname LIKE $1 END)
ORDER BY 1, 2
