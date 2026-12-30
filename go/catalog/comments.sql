SELECT n.nspname AS "Schema", o.name AS "Name", o.kind AS "Type", d.description AS "Description"
FROM pg_catalog.pg_description d
JOIN (
    SELECT oid, conname AS name, connamespace AS ns, 'constraint' AS kind, 'pg_catalog.pg_constraint'::regclass AS catalog
    FROM pg_catalog.pg_constraint
    UNION ALL
    SELECT t.oid, t.tgname, c.relnamespace, 'trigger', 'pg_catalog.pg_trigger'::regclass
    FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
    UNION ALL
    SELECT r.oid, r.rulename, c.relnamespace, 'rule', 'pg_catalog.pg_rewrite'::regclass
    FROM pg_catalog.pg_rewrite r JOIN pg_catalog.pg_class c ON c.oid = r.ev_class
    UNION ALL
    SELECT oid, oprname, oprnamespace, 'operator', 'pg_catalog.pg_operator'::regclass
    FROM pg_catalog.pg_operator
) o ON o.catalog = d.classoid AND o.oid = d.objoid
JOIN pg_catalog.pg_namespace n ON n.oid = o.ns
WHERE (CASE WHEN $2::text = '' THEN true ELSE n.nspname LIKE $2 END)
  AND (CASE WHEN $1::text = '' THEN n.nspname NOT IN ('pg_catalog', 'information_schema') ELSE o.name LIKE $1 END)
ORDER BY 1, 2
