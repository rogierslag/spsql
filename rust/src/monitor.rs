pub fn query(command: &str) -> Option<&'static str> {
    Some(match command {
        r"\activity" => include_str!("../../go/monitor/activity.sql"),
        r"\locks" => include_str!("../../go/monitor/locks.sql"),
        r"\progress" => include_str!("../../go/monitor/progress.sql"),
        r"\transactions" => include_str!("../../go/monitor/transactions.sql"),
        r"\replication" => include_str!("../../go/monitor/replication.sql"),
        r"\connections" => include_str!("../../go/monitor/connections.sql"),
        r"\sizes" => include_str!("../../go/monitor/sizes.sql"),
        r"\vacuum" => include_str!("../../go/monitor/vacuum.sql"),
        _ => return None,
    })
}
