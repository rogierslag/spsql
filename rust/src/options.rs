use getopts::Options;
use percent_encoding::{NON_ALPHANUMERIC, utf8_percent_encode};
use postgres_client::Config;
use std::{
    env,
    io::{self, IsTerminal},
};

pub struct Output {
    pub quiet: bool,
    pub tuples: bool,
    pub unaligned: bool,
    pub raw: bool,
    pub separator: String,
}

pub fn parse() -> Result<Option<(Config, Output)>, String> {
    let mut flags = Options::new();
    flags
        .optopt("h", "host", "host or socket directory", "HOST")
        .optopt("p", "port", "server port", "PORT")
        .optopt("U", "username", "database user", "USER")
        .optopt(
            "d",
            "dbname",
            "database name or connection string",
            "DBNAME",
        )
        .optflag("q", "quiet", "suppress status messages")
        .optflag("t", "tuples-only", "omit column names")
        .optflag("A", "no-align", "unaligned output")
        .optopt("F", "field-separator", "column separator", "SEP")
        .optflag("", "help", "show help");
    let m = flags
        .parse(env::args().skip(1))
        .map_err(|_| "invalid arguments")?;
    if m.opt_present("help") {
        println!(
            "{}",
            flags.usage("Usage: spsql-rust [OPTIONS] [DBNAME [USER]]")
        );
        return Ok(None);
    }
    let mut pos = m.free.iter().cloned();
    let db = m.opt_str("dbname").or_else(|| pos.next());
    let user = m.opt_str("username").or_else(|| pos.next());
    let host = m.opt_str("host");
    let port = m.opt_str("port");
    if pos.next().is_some()
        || [&db, &user, &host, &port]
            .iter()
            .any(|v| v.as_deref() == Some(""))
    {
        return Err("invalid connection arguments".into());
    }
    if port
        .as_ref()
        .is_some_and(|p| p.parse::<u16>().unwrap_or(0) == 0)
    {
        return Err("invalid port".into());
    }
    let (dsn, dbname) = match db {
        Some(s)
            if s.contains('=')
                || s.starts_with("postgresql://")
                || s.starts_with("postgres://") =>
        {
            (s, None)
        }
        other => (String::new(), other),
    };
    let defaults = [
        ("host", host.or_else(|| env::var("PGHOST").ok())),
        ("port", port.or_else(|| env::var("PGPORT").ok())),
        ("user", user.or_else(|| env::var("PGUSER").ok())),
        ("dbname", dbname.or_else(|| env::var("PGDATABASE").ok())),
        ("sslmode", env::var("PGSSLMODE").ok()),
        ("sslrootcert", env::var("PGSSLROOTCERT").ok()),
    ];
    let input = with_defaults(&dsn, &defaults);
    let mut cfg = Config::parse(&input).map_err(|_| "invalid connection settings")?;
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
    let unaligned = m.opt_present("no-align");
    let output = Output {
        quiet: m.opt_present("quiet"),
        tuples: m.opt_present("tuples-only"),
        unaligned,
        raw: unaligned && !io::stdout().is_terminal(),
        separator: m
            .opt_str("field-separator")
            .unwrap_or_else(|| if unaligned { "|" } else { "\t" }.into()),
    };
    Ok(Some((cfg, output)))
}

// Config::parse fills omitted fields with driver defaults, so merge before
// parsing. Explicit parameters in the DSN have the final say.
fn with_defaults(dsn: &str, defaults: &[(&str, Option<String>)]) -> String {
    let values = defaults
        .iter()
        .filter_map(|(k, v)| v.as_deref().filter(|v| !v.is_empty()).map(|v| (*k, v)));
    let Some(uri) = dsn
        .strip_prefix("postgresql://")
        .or_else(|| dsn.strip_prefix("postgres://"))
    else {
        let mut params = String::new();
        for (key, value) in values {
            let escaped = value.replace('\\', "\\\\").replace('\'', "\\'");
            params.push_str(&format!("{key}='{escaped}' "));
        }
        return params + dsn;
    };
    let (base, query) = uri.split_once('?').unwrap_or((uri, ""));
    let (authority, path) = base.split_once('/').unwrap_or((base, ""));
    let (user, endpoint) = authority.rsplit_once('@').unwrap_or(("", authority));
    let (host, port) = endpoint
        .rsplit_once(':')
        .filter(|(_, p)| !p.contains(']'))
        .unwrap_or((endpoint, ""));
    let mut result = format!("postgresql://{base}?");
    for (key, value) in values {
        let explicit = match key {
            "user" => !user.split(':').next().unwrap_or("").is_empty(),
            "host" => !host.is_empty(),
            "port" => !port.is_empty(),
            "dbname" => !path.is_empty(),
            _ => false,
        };
        if !explicit {
            result.push_str(&format!(
                "{}={}&",
                key,
                utf8_percent_encode(value, NON_ALPHANUMERIC)
            ))
        }
    }
    result + query
}
