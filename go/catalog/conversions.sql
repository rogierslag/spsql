SELECT n.nspname AS "Schema", c.conname AS "Name",
       pg_catalog.pg_encoding_to_char(c.conforencoding) AS "Source",
       pg_catalog.pg_encoding_to_char(c.contoencoding) AS "Destination"
--+  , c.condefault AS "Default"
FROM pg_catalog.pg_conversion c JOIN pg_catalog.pg_namespace n ON n.oid = c.connamespace
WHERE (CASE WHEN $2::text = '' THEN pg_catalog.pg_conversion_is_visible(c.oid) ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE c.conname LIKE $1 END)
ORDER BY 1, 2
