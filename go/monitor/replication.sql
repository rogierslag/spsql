SELECT pid, application_name, client_addr, state, sync_state,
       pg_catalog.pg_wal_lsn_diff(sent_lsn, replay_lsn) AS sent_not_replayed_bytes,
       write_lag, flush_lag, replay_lag
FROM pg_catalog.pg_stat_replication
ORDER BY application_name, pid
