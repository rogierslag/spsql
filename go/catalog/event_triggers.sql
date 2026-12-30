SELECT evtname AS "Name", evtevent AS "Event", evtenabled AS "Enabled", evtfoid::regproc AS "Function"
--+  , evttags AS "Tags"
FROM pg_catalog.pg_event_trigger
WHERE (CASE WHEN $1::text = '' THEN true ELSE evtname LIKE $1 END)
ORDER BY 1
