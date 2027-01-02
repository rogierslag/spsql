/* spsql completion */
-- Bind schema, relation, enum column, prefix, quoting mode and object kind.
WITH input AS NOT MATERIALIZED (
    SELECT $1::pg_catalog.text AS ns, $2::pg_catalog.text AS rel, $3::pg_catalog.text AS col,
           $4::pg_catalog.text AS prefix, $5::pg_catalog.text AS quoting, $6::pg_catalog.text AS kind,
           $7::pg_catalog.text AS join_ns, $8::pg_catalog.text AS join_rel
), relations AS NOT MATERIALIZED (
    SELECT c.oid, c.relname::pg_catalog.text AS name, c.relkind
    FROM input, pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid OPERATOR(pg_catalog.=) c.relnamespace
    WHERE CASE WHEN ns OPERATOR(pg_catalog.=) ''
               THEN pg_catalog.pg_table_is_visible(c.oid)
               ELSE n.nspname::pg_catalog.text OPERATOR(pg_catalog.=) ns END
      AND (ns OPERATOR(pg_catalog.<>) '' OR prefix OPERATOR(pg_catalog.<>) ''
           OR rel OPERATOR(pg_catalog.<>) '' OR n.nspname::pg_catalog.text OPERATOR(pg_catalog.<>) 'pg_catalog')
), matching_columns AS (
    SELECT CASE WHEN col OPERATOR(pg_catalog.=) '' THEN a.attname::pg_catalog.text ELSE e.enumlabel::pg_catalog.text END AS name
    FROM input CROSS JOIN relations r
    JOIN pg_catalog.pg_attribute a ON a.attrelid OPERATOR(pg_catalog.=) r.oid
    LEFT JOIN pg_catalog.pg_enum e ON e.enumtypid OPERATOR(pg_catalog.=) a.atttypid AND col OPERATOR(pg_catalog.<>) ''
    WHERE kind OPERATOR(pg_catalog.=) ANY ('{column,expression}'::pg_catalog.text[]) AND r.name OPERATOR(pg_catalog.=) rel
      AND a.attnum OPERATOR(pg_catalog.>) 0 AND NOT a.attisdropped
      AND (col OPERATOR(pg_catalog.=) '' OR a.attname::pg_catalog.text OPERATOR(pg_catalog.=) col)
      AND (col OPERATOR(pg_catalog.<>) '' OR pg_catalog.starts_with(a.attname::pg_catalog.text, prefix))
      AND (join_rel OPERATOR(pg_catalog.=) '' OR EXISTS (
          SELECT 1 FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid OPERATOR(pg_catalog.=) c.relnamespace
          JOIN pg_catalog.pg_attribute b ON b.attrelid OPERATOR(pg_catalog.=) c.oid
          WHERE c.relname::pg_catalog.text OPERATOR(pg_catalog.=) join_rel
            AND b.attname OPERATOR(pg_catalog.=) a.attname AND b.attnum OPERATOR(pg_catalog.>) 0 AND NOT b.attisdropped
            AND CASE WHEN join_ns OPERATOR(pg_catalog.=) '' THEN pg_catalog.pg_table_is_visible(c.oid)
                     ELSE n.nspname::pg_catalog.text OPERATOR(pg_catalog.=) join_ns END))
), candidates AS (
    SELECT name, false AS schema_name FROM input, relations
    WHERE (kind OPERATOR(pg_catalog.=) 'relation' AND relkind OPERATOR(pg_catalog.=) ANY ('{r,p,v,m,f}'::pg_catalog."char"[]))
       OR (kind OPERATOR(pg_catalog.=) 'index' AND relkind OPERATOR(pg_catalog.=) ANY ('{i,I}'::pg_catalog."char"[]))
       OR (kind OPERATOR(pg_catalog.=) 'sequence' AND relkind OPERATOR(pg_catalog.=) 'S')
       OR (kind OPERATOR(pg_catalog.=) 'view' AND relkind OPERATOR(pg_catalog.=) ANY ('{v,m}'::pg_catalog."char"[]))
    UNION ALL
    SELECT nspname::pg_catalog.text, kind OPERATOR(pg_catalog.<>) 'schema'
    FROM input, pg_catalog.pg_namespace
    WHERE ns OPERATOR(pg_catalog.=) '' AND kind OPERATOR(pg_catalog.=) ANY ('{relation,index,sequence,view,schema,function,procedure,type}'::pg_catalog.text[])
    UNION ALL
    SELECT name, false FROM matching_columns
    UNION ALL
    SELECT p.proname::pg_catalog.text, false FROM input, pg_catalog.pg_proc p
    JOIN pg_catalog.pg_namespace n ON n.oid OPERATOR(pg_catalog.=) p.pronamespace
    WHERE ((kind OPERATOR(pg_catalog.=) 'procedure' AND p.prokind OPERATOR(pg_catalog.=) 'p')
        OR (kind OPERATOR(pg_catalog.=) 'function' AND p.prokind OPERATOR(pg_catalog.<>) 'p')
        OR (kind OPERATOR(pg_catalog.=) 'expression' AND p.prokind OPERATOR(pg_catalog.<>) 'p'
            AND NOT EXISTS (SELECT 1 FROM matching_columns)))
      AND CASE WHEN ns OPERATOR(pg_catalog.=) '' OR kind OPERATOR(pg_catalog.=) 'expression'
               THEN pg_catalog.pg_function_is_visible(p.oid)
               ELSE n.nspname::pg_catalog.text OPERATOR(pg_catalog.=) ns END
    UNION ALL
    SELECT t.typname::pg_catalog.text, false FROM input, pg_catalog.pg_type t
    JOIN pg_catalog.pg_namespace n ON n.oid OPERATOR(pg_catalog.=) t.typnamespace
    WHERE kind OPERATOR(pg_catalog.=) 'type' AND t.typisdefined
      AND CASE WHEN ns OPERATOR(pg_catalog.=) '' THEN pg_catalog.pg_type_is_visible(t.oid)
               ELSE n.nspname::pg_catalog.text OPERATOR(pg_catalog.=) ns END
    UNION ALL
    SELECT conname::pg_catalog.text, false FROM input, relations r
    JOIN pg_catalog.pg_constraint ON conrelid OPERATOR(pg_catalog.=) r.oid
    WHERE kind OPERATOR(pg_catalog.=) 'constraint' AND r.name OPERATOR(pg_catalog.=) rel
    UNION ALL
    SELECT tgname::pg_catalog.text, false FROM input, relations r
    JOIN pg_catalog.pg_trigger ON tgrelid OPERATOR(pg_catalog.=) r.oid
    WHERE kind OPERATOR(pg_catalog.=) 'trigger' AND r.name OPERATOR(pg_catalog.=) rel AND NOT tgisinternal
    UNION ALL
    SELECT rolname, false FROM input, pg_catalog.pg_roles WHERE kind OPERATOR(pg_catalog.=) 'role'
    UNION ALL
    SELECT datname, false FROM input, pg_catalog.pg_database WHERE kind OPERATOR(pg_catalog.=) 'database'
    UNION ALL
    SELECT spcname, false FROM input, pg_catalog.pg_tablespace WHERE kind OPERATOR(pg_catalog.=) 'tablespace'
    UNION ALL
    SELECT extname, false FROM input, pg_catalog.pg_extension WHERE kind OPERATOR(pg_catalog.=) 'extension'
    UNION ALL
    SELECT lanname, false FROM input, pg_catalog.pg_language WHERE kind OPERATOR(pg_catalog.=) 'language'
    UNION ALL
    SELECT amname, false FROM input, pg_catalog.pg_am WHERE kind OPERATOR(pg_catalog.=) 'method'
    UNION ALL
    SELECT name, false FROM input, pg_catalog.pg_settings WHERE kind OPERATOR(pg_catalog.=) 'setting'
    UNION ALL
    SELECT name, false FROM input, pg_catalog.pg_cursors WHERE kind OPERATOR(pg_catalog.=) 'cursor'
    UNION ALL
    SELECT name, false FROM input, pg_catalog.pg_prepared_statements WHERE kind OPERATOR(pg_catalog.=) 'prepared'
)
SELECT DISTINCT CASE WHEN col OPERATOR(pg_catalog.<>) ''
              THEN pg_catalog.format($$'%s'$$, pg_catalog.replace(name, $$'$$, $$''$$))
            WHEN quoting OPERATOR(pg_catalog.=) '"'
              THEN pg_catalog.format('"%s"', pg_catalog.replace(name, '"', '""'))
            ELSE pg_catalog.quote_ident(name) END
       OPERATOR(pg_catalog.||) CASE WHEN schema_name THEN '.' ELSE '' END AS suggestion
FROM input, candidates
WHERE pg_catalog.starts_with(name, prefix)
ORDER BY suggestion
LIMIT 101
