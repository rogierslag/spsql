SELECT name AS "Name", CASE WHEN name IN ('primary_conninfo', 'archive_command', 'restore_command', 'ssl_passphrase_command')
       OR name LIKE '%.%' THEN '[redacted]' ELSE setting END AS "Setting"
--+  , source AS "Source", context AS "Context"
FROM pg_catalog.pg_settings
WHERE ($1::text <> '' OR source <> 'default')
  AND (CASE WHEN $1::text = '' THEN true ELSE name LIKE $1 END)
ORDER BY 1
