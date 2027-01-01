WITH progress AS (
    SELECT pid, datname, relid, 'VACUUM' AS operation, phase,
           heap_blks_scanned AS done, heap_blks_total AS total, 'blocks' AS unit
    FROM pg_catalog.pg_stat_progress_vacuum
    UNION ALL
    SELECT pid, datname, relid, command, phase, blocks_done, blocks_total, 'blocks'
    FROM pg_catalog.pg_stat_progress_create_index
    UNION ALL
    SELECT pid, datname, relid, 'ANALYZE', phase, sample_blks_scanned, sample_blks_total, 'sample blocks'
    FROM pg_catalog.pg_stat_progress_analyze
    UNION ALL
    SELECT pid, datname, relid, command, phase, heap_blks_scanned, heap_blks_total, 'blocks'
    FROM pg_catalog.pg_stat_progress_cluster
    UNION ALL
    SELECT pid, datname, relid, command, type, bytes_processed, NULLIF(bytes_total, 0), 'bytes'
    FROM pg_catalog.pg_stat_progress_copy
    UNION ALL
    SELECT pid, NULL, NULL, 'BASE BACKUP', phase, backup_streamed, backup_total, 'bytes'
    FROM pg_catalog.pg_stat_progress_basebackup
)
SELECT pid, datname AS database, operation,
       CASE WHEN datname = pg_catalog.current_database() THEN NULLIF(relid, 0)::pg_catalog.regclass::text
            ELSE NULLIF(relid, 0)::text END AS relation,
       phase, done, total, unit
FROM progress
ORDER BY pid, operation
