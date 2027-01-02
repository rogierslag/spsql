use crate::wire::{Request, Wire};

// SQL PREPARE can reuse a deallocated name. Verify source and exact text
// on this connection immediately before Bind or Close.
const VERIFY: &str = r#"SELECT 1 FROM pg_catalog.pg_prepared_statements
 WHERE NOT from_sql AND name COLLATE pg_catalog."C" OPERATOR(pg_catalog.=) $1
 AND statement COLLATE pg_catalog."C" OPERATOR(pg_catalog.=) $2"#;
use crate::options::Target;
use postgres_client::{Host, TxStatus};

pub enum PreparedStatus {
    Valid,
    Stale,
    VerificationFailed,
}

pub struct Connection {
    pub(crate) client: Wire,
    pub output: crate::options::Output,
    pub failed: bool,
    pub label: String,
    prompt_password: bool,
    tags: std::collections::VecDeque<String>,
    omitted: usize,
}

impl Connection {
    pub fn open(
        target: Target,
        prompt_password: bool,
        output: crate::options::Output,
    ) -> Result<Self, Box<dyn std::error::Error>> {
        let (client, label) = Self::connect(target, prompt_password)?;
        Ok(Self {
            client,
            output,
            label,
            prompt_password,
            failed: false,
            tags: Default::default(),
            omitted: 0,
        })
    }

    pub fn switch(&mut self, target: Target) -> Result<(), Box<dyn std::error::Error>> {
        let (client, label) = Self::connect(target, self.prompt_password)?;
        self.client = client;
        self.label = label;
        Ok(())
    }

    fn connect(
        target: Target,
        prompt_password: bool,
    ) -> Result<(Wire, String), Box<dyn std::error::Error>> {
        let Target {
            config: cfg,
            address,
        } = target;
        let cfg = cfg.application_name("spsql-rust");
        cfg.validate()?;
        let host = match cfg.get_host() {
            Host::Tcp(h) => address.map_or_else(|| h.clone(), |ip| ip.to_string()),
            Host::Unix(path) => path.display().to_string(),
        };
        let label = format!(
            "[{}] {}@{}:{}/{}",
            std::env::var("SPSQL_ENV")
                .ok()
                .filter(|s| !s.is_empty())
                .as_deref()
                .unwrap_or("UNLABELLED"),
            cfg.get_user(),
            host,
            cfg.get_port(),
            cfg.get_dbname()
        )
        .escape_debug()
        .to_string();
        // Retry only startup, before a session exists or any SQL can run.
        let client = match Wire::open(cfg.clone(), address) {
            Err(err)
                if prompt_password
                    && cfg.get_password().is_none()
                    && matches!(err.downcast_ref::<postgres_client::Error>(),
                        Some(postgres_client::Error::Auth(message))
                        if message.starts_with("server requested") && message.ends_with("was configured")) =>
            {
                let Some(password) = crate::password::login_password()? else {
                    return Err(err);
                };
                Wire::open(cfg.password(password), address)?
            }
            result => result?,
        };
        if !matches!(client.status, TxStatus::Idle) {
            return Err("expected idle connection".into());
        }
        Ok((client, label))
    }
    pub fn state(&self) -> &'static str {
        match self.client.status {
            TxStatus::Idle => "LOCKED",
            TxStatus::InTx => "TX",
            TxStatus::FailedTx => "FAILED",
        }
    }
    pub fn review(&self) -> std::io::Result<()> {
        use std::io::Write;
        let mut out = std::io::stderr().lock();
        writeln!(out, "Commit on {}", self.label)?;
        writeln!(
            out,
            "Executed statements (including any rolled back to savepoints)"
        )?;
        if self.omitted > 0 {
            writeln!(out, "  {} earlier statements omitted", self.omitted)?;
        }
        for tag in &self.tags {
            writeln!(out, "  {}", tag.escape_debug())?;
        }
        out.flush()
    }
    pub fn show_error(&self) {
        eprintln!("{}", self.client.last_error);
    }
    fn record(&mut self, tag: String) {
        if self.tags.len() == 20 {
            self.tags.pop_front();
            self.omitted += 1
        }
        self.tags.push_back(tag)
    }
    pub fn copy(&mut self, t: &mut crate::files::Transfer) -> Result<(), String> {
        let _interrupt = crate::files::Interrupt::install().map_err(|e| e.to_string())?;
        let result = self.client.exchange(
            &t.sql.clone(),
            &[],
            &self.output,
            Request::Execute,
            Some(t),
            None,
        );
        let local = t.finish();
        if !t.input && (local.is_err() || !matches!(result, Ok(Some(_)))) {
            eprintln!("Incomplete export.")
        }
        if let Err(e) = local {
            self.failed = true;
            eprintln!("{e}")
        }
        match result.map_err(|e| format!("Session stopped. {e}"))? {
            Some(tag) => self.record(tag),
            None => self.failed = true,
        }
        Ok(())
    }
    pub fn capture(
        &mut self,
        sql: &str,
        review: bool,
    ) -> Result<Option<crate::variables::Capture>, String> {
        let mut capture = crate::variables::Capture::default();
        let start = std::time::Instant::now();
        let tag = self
            .client
            .exchange(
                sql,
                &[],
                &self.output,
                Request::Execute,
                None,
                Some(crate::wire::Capture::Variables(&mut capture)),
            )
            .map_err(|e| format!("Session stopped. {e}"))?;
        if review && self.output.timing {
            println!("Time: {:.3} ms", start.elapsed().as_secs_f64() * 1000.0)
        }
        if let Some(tag) = tag {
            if review {
                self.record(tag);
            }
            Ok(Some(capture))
        } else {
            Ok(None)
        }
    }
    pub fn execute(&mut self, sql: &str, params: &[String]) -> Result<(), String> {
        self.request(sql, params, Request::Execute)
    }
    pub fn describe(&mut self, sql: &str) -> Result<(), String> {
        self.request(sql, &[], Request::Describe)
    }
    pub fn verify_prepared(&mut self, name: &str, sql: &str) -> Result<PreparedStatus, String> {
        let tag = self
            .client
            .execute(
                VERIFY,
                &[name.into(), sql.into()],
                &self.output,
                Request::Internal,
            )
            .map_err(|e| format!("Session stopped. {e}"))?;
        match (self.state(), tag.as_deref()) {
            ("TX", Some("SELECT 1")) => Ok(PreparedStatus::Valid),
            ("TX", Some("SELECT 0")) => Ok(PreparedStatus::Stale),
            ("FAILED", None) => {
                self.failed = true;
                Ok(PreparedStatus::VerificationFailed)
            }
            _ => Err("Session stopped. Unexpected prepared statement verification result.".into()),
        }
    }
    pub fn request(
        &mut self,
        sql: &str,
        params: &[String],
        request: Request<'_>,
    ) -> Result<(), String> {
        let start = std::time::Instant::now();
        let mut pivot = crate::crosstab::Crosstab::default();
        let result = if request == Request::Crosstab {
            self.client.exchange(
                sql,
                params,
                &self.output,
                request,
                None,
                Some(crate::wire::Capture::Pivot(&mut pivot)),
            )
        } else {
            self.client.execute(sql, params, &self.output, request)
        };
        if self.output.timing && sql != crate::TRANSACTION_LIMITS {
            println!("Time: {:.3} ms", start.elapsed().as_secs_f64() * 1000.0)
        }
        match result {
            Ok(tag) => {
                self.failed |= tag.is_none();
                if tag.is_some()
                    && let Some(problem) = pivot.problem
                {
                    self.failed = true;
                    eprintln!("Refused. {problem}");
                }
                if self.state() == "LOCKED" {
                    self.tags.clear();
                    self.omitted = 0;
                } else if let Some(tag) = tag
                    && matches!(
                        request,
                        Request::Execute
                            | Request::Password
                            | Request::Crosstab
                            | Request::Named(_)
                    )
                    && tag != "BEGIN"
                    && sql != crate::TRANSACTION_LIMITS
                {
                    self.record(tag);
                }
                Ok(())
            }
            Err(e) => Err(format!("Session stopped. Verify any pending commit. {e}")),
        }
    }
}
