use crate::wire::Wire;
use postgres_client::{Config, Host, TxStatus};

pub struct Connection {
    client: Wire,
    output: crate::options::Output,
    pub failed: bool,
    pub label: String,
}

impl Connection {
    pub fn open(
        cfg: Config,
        output: crate::options::Output,
    ) -> Result<Self, Box<dyn std::error::Error>> {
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
            output,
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
        match self.client.execute(sql, &self.output) {
            Ok(ok) => {
                self.failed |= !ok;
                Ok(())
            }
            Err(e) => Err(format!("Session stopped. Verify any pending commit. {e}")),
        }
    }
}
