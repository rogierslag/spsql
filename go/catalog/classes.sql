SELECT a.amname AS "Method", c.opcname AS "Class", c.opcintype::regtype AS "Input type"
--+  , c.opcdefault AS "Default", c.opcfamily AS "Family OID"
FROM pg_catalog.pg_opclass c JOIN pg_catalog.pg_am a ON a.oid = c.opcmethod
WHERE (CASE WHEN $1::text = '' THEN true ELSE a.amname LIKE $1 END)
ORDER BY 1, 2
