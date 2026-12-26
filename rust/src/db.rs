use postgres_client::{Config, Host, Row, SslMode, TxStatus, blocking::Conn, types::Type};
use std::env;

pub struct Connection {
    client: Conn,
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
        let client = Conn::connect(cfg.application_name("spsql-rust"))?;
        Ok(Self { client, label })
    }
    pub fn state(&self) -> &'static str {
        match self.client.tx_status() {
            TxStatus::Idle => "LOCKED",
            TxStatus::InTx => "TX",
            TxStatus::FailedTx => "FAILED",
        }
    }
    pub fn execute(&mut self, sql: &str) -> Result<(), String> {
        match self.query(sql) {
            Ok(()) => Ok(()),
            Err(e) if e.as_db_error().is_some() && !e.is_closed() => {
                println!("{}", e.to_string().escape_debug());
                Ok(())
            }
            Err(e) => Err(format!("Session stopped. Verify any pending commit. {e}")),
        }
    }
    fn query(&mut self, sql: &str) -> postgres_client::Result<()> {
        // One extended-protocol Parse per request. Never fall back to simple queries.
        let mut pipe = self.client.pipeline()?;
        let handle = pipe.query_typed(sql, &[])?;
        let result = pipe.send()?;
        let rows = result.rows(handle)?;
        if let Some(first) = rows.first() {
            let mut table = vec![
                first
                    .columns()
                    .iter()
                    .map(|c| c.name().escape_debug().to_string())
                    .collect::<Vec<_>>(),
            ];
            for row in rows {
                table.push(
                    (0..row.len())
                        .map(|i| cell(row, i))
                        .collect::<postgres_client::Result<_>>()?,
                );
            }
            let widths: Vec<_> = (0..first.len())
                .map(|i| {
                    table
                        .iter()
                        .map(|r| r[i].chars().count())
                        .max()
                        .unwrap_or(0)
                })
                .collect();
            for row in table {
                for (value, width) in row.iter().zip(&widths) {
                    print!("{value:width$}  ")
                }
                println!();
            }
        }
        if let Some(tag) = result.query_command_tag(handle)? {
            println!("{tag}")
        }
        Ok(())
    }
}

fn cell(row: &Row, i: usize) -> postgres_client::Result<String> {
    let Some(raw) = row.try_get_raw(i)? else {
        return Ok("<NULL>".into());
    };
    let ty = row.columns()[i].type_();
    Ok(match *ty {
        Type::INT2 => row.try_get::<_, i16>(i)?.to_string(),
        Type::INT4 => row.try_get::<_, i32>(i)?.to_string(),
        Type::INT8 => row.try_get::<_, i64>(i)?.to_string(),
        Type::FLOAT4 => row.try_get::<_, f32>(i)?.to_string(),
        Type::FLOAT8 => row.try_get::<_, f64>(i)?.to_string(),
        Type::BOOL => row.try_get::<_, bool>(i)?.to_string(),
        Type::TEXT | Type::VARCHAR | Type::BPCHAR | Type::NAME | Type::UNKNOWN | Type::JSON => row
            .try_get_str(i)?
            .unwrap_or_default()
            .escape_debug()
            .to_string(),
        _ => format!("<{} {raw:02x?}>", ty.name()),
    })
}
