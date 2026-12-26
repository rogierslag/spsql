use crate::wire::Wire;
use postgres_client::{Config, Host, SslMode, TxStatus};
use std::env;

pub struct Connection {
    client: Wire,
    pub failed: bool,
    pub label: String,
}

impl Connection {
    pub fn open(input: &str) -> Result<Self, Box<dyn std::error::Error>> {
        let mut cfg = Config::parse(input).map_err(|_| "Invalid connection string")?;
        if input.is_empty() {
            if let Ok(v) = env::var("PGHOST") {
                cfg = cfg.host(v)
            }
            if let Ok(v) = env::var("PGPORT") {
                cfg = cfg.port(v.parse()?)
            }
            if let Ok(v) = env::var("PGDATABASE") {
                cfg = cfg.dbname(v)
            }
        }
        if cfg.get_password().is_none()
            && let Ok(v) = env::var("PGPASSWORD")
        {
            cfg = cfg.password(v)
        }
        if cfg.get_options().is_none()
            && let Ok(v) = env::var("PGOPTIONS")
        {
            cfg = cfg.options(v)
        }
        if let Ok(v) = env::var("PGSSLMODE") {
            cfg = cfg.ssl_mode(SslMode::parse(&v)?)
        }
        if let Ok(v) = env::var("PGSSLROOTCERT") {
            cfg = cfg.ssl_root_cert(v)
        }
        cfg.validate()?;
        let host = match cfg.get_host() {
            Host::Tcp(h) => h.clone(),
            Host::Unix(path) => path.display().to_string(),
        };
        let label = format!(
            "{}@{}:{}/{}",
            cfg.get_user(),
            host,
            cfg.get_port(),
            cfg.get_dbname()
        )
        .escape_debug()
        .to_string();
        let client = Wire::open(cfg.application_name("spsql-rust"))?;
        Ok(Self {
            client,
            label,
            failed: false,
        })
    }
    pub fn state(&self) -> &'static str {
        match self.client.status {
            TxStatus::Idle => "LOCKED",
            TxStatus::InTx => "TX",
            TxStatus::FailedTx => "FAILED",
        }
    }
    pub fn execute(&mut self, sql: &str) -> Result<(), String> {
        match self.client.execute(sql) {
            Ok(ok) => {
                self.failed |= !ok;
                Ok(())
            }
            Err(e) => Err(format!("Session stopped. Verify any pending commit. {e}")),
        }
    }
}
