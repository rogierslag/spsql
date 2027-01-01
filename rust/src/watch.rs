use crate::{db::Connection, files::Interrupt, wire::Request};
use std::{
    sync::mpsc,
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

pub struct Options {
    interval: Duration,
    count: Option<u32>,
    minimum: Option<u32>,
}

pub fn parse(command: &str) -> Option<Options> {
    let (mut interval, mut count, mut minimum) = (None, None, None);
    for arg in command.split_whitespace().skip(1) {
        let (key, value) = arg.split_once('=').unwrap_or(("i", arg));
        if !value.bytes().all(|b| b.is_ascii_digit() || b == b'.') {
            return None;
        }
        match key {
            "i" | "interval" if interval.is_none() => {
                let seconds = value.parse::<f64>().ok()?;
                if !(0.001..=86400.).contains(&seconds) {
                    return None;
                }
                interval = Some(Duration::from_secs_f64(seconds));
            }
            "c" | "count" | "m" | "min_rows" => {
                let n = value.parse::<i32>().ok()?;
                let target = if key.starts_with('m') {
                    &mut minimum
                } else {
                    &mut count
                };
                if n <= 0 || target.is_some() {
                    return None;
                }
                *target = Some(n as u32);
            }
            _ => return None,
        }
    }
    Some(Options {
        interval: interval.unwrap_or(Duration::from_secs(2)),
        count,
        minimum,
    })
}

const POLL: Duration = Duration::from_millis(50);

impl Connection {
    pub fn monitor_once(&mut self, sql: &str) -> Result<(), String> {
        let interrupt = Interrupt::install().map_err(|e| e.to_string())?;
        self.watch_sample(sql, &interrupt)?;
        Ok(())
    }

    pub fn watch(&mut self, sql: &str, options: Options) -> Result<(), String> {
        let interrupt = Interrupt::install().map_err(|e| e.to_string())?;
        for sample in 1u64.. {
            if interrupt.interrupted() {
                break;
            }
            if !self.output.quiet {
                let now = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .unwrap_or_default()
                    .as_secs();
                eprintln!(
                    "Watch {sample} | READ ONLY | every {}s | {:02}:{:02}:{:02} UTC",
                    options.interval.as_secs_f64(),
                    now / 3600 % 24,
                    now / 60 % 60,
                    now % 60
                );
            }
            let Some(rows) = self.watch_sample(sql, &interrupt)? else {
                break;
            };
            if options.count.map(u64::from) == Some(sample)
                || rows < u64::from(options.minimum.unwrap_or(0))
            {
                break;
            }
            let start = Instant::now();
            while !interrupt.interrupted() && start.elapsed() < options.interval {
                thread::sleep(POLL.min(options.interval.saturating_sub(start.elapsed())));
            }
        }
        Ok(())
    }

    fn watch_sample(&mut self, sql: &str, interrupt: &Interrupt) -> Result<Option<u64>, String> {
        let begin = self
            .client
            .execute("BEGIN READ ONLY", &[], &self.output, Request::Internal)
            .map_err(|e| e.to_string())?;
        if begin.is_none() && self.state() == "LOCKED" {
            self.failed = true;
            return Ok(None);
        }
        let mut tag = begin;
        if tag.is_some() && self.state() == "TX" {
            tag = self
                .client
                .execute(
                    crate::TRANSACTION_LIMITS,
                    &[],
                    &self.output,
                    Request::Internal,
                )
                .map_err(|e| e.to_string())?;
        }
        if tag.is_some() && self.state() == "TX" && !interrupt.interrupted() {
            let cancel = self.client.cancel.clone();
            let start = Instant::now();
            // Join the cancellation worker before sending ROLLBACK.
            tag = thread::scope(|scope| {
                let (done, wait) = mpsc::channel::<()>();
                scope.spawn(move || {
                    while let Err(mpsc::RecvTimeoutError::Timeout) = wait.recv_timeout(POLL) {
                        if interrupt.interrupted() {
                            if cancel.send().is_err() {
                                eprintln!(
                                    "Cancel request failed. Waiting for the query to finish."
                                );
                            }
                            break;
                        }
                    }
                });
                let result = self
                    .client
                    .execute(sql, &[], &self.output, Request::Execute);
                drop(done);
                result
            })
            .map_err(|e| e.to_string())?;
            if self.output.timing {
                println!("Time: {:.3} ms", start.elapsed().as_secs_f64() * 1000.);
            }
        }
        if self.state() != if tag.is_some() { "TX" } else { "FAILED" } {
            return Err("watch stopped with uncertain connection state".into());
        }
        let rollback = self
            .client
            .execute("ROLLBACK", &[], &self.output, Request::Internal)
            .map_err(|e| e.to_string())?;
        if rollback.as_deref() != Some("ROLLBACK") || self.state() != "LOCKED" {
            return Err("watch rollback failed".into());
        }
        if tag.is_none() {
            self.failed = !(interrupt.interrupted()
                && self
                    .client
                    .last_error
                    .lines()
                    .any(|line| line == "SQLSTATE: 57014"));
            return Ok(None);
        }
        if interrupt.interrupted() {
            return Ok(None);
        }
        tag.as_deref()
            .and_then(|t| t.strip_prefix("SELECT "))
            .and_then(|n| n.parse().ok())
            .map(Some)
            .ok_or_else(|| "unexpected watch result".into())
    }
}
