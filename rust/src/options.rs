use getopts::Options;
use percent_encoding::{NON_ALPHANUMERIC, utf8_percent_encode};
use postgres_client::Config;
use std::{
    env,
    io::{self, IsTerminal},
};

pub struct Output {
    pub file: Option<std::fs::File>,
    pub title: String,
    pub null: Option<String>,
    pub custom_separator: bool,
    pub footer: bool,
    pub quiet: bool,
    pub expanded: bool,
    pub timing: bool,
    pub hide_limits: bool,
    pub tuples: bool,
    pub unaligned: bool,
    pub raw: bool,
    pub separator: String,
    pub record_separator: String,
    pub csv: bool,
}

pub enum Action {
    Command(String),
    File(String),
}

pub struct Invocation {
    pub settings: Settings,
    pub output: Output,
    pub vars: crate::variables::Variables,
    pub actions: Vec<Action>,
    pub stop_on_error: bool,
}

pub fn parse() -> Result<Option<Invocation>, String> {
    let mut flags = Options::new();
    flags
        .optmulti(
            "c",
            "command",
            "execute one SQL statement (repeatable)",
            "SQL",
        )
        .optmulti("f", "file", "read a script (- for stdin)", "FILE")
        .optmulti("v", "set", "set a user variable", "NAME=VALUE")
        .optmulti("h", "host", "host or socket directory", "HOST")
        .optmulti("p", "port", "server port", "PORT")
        .optmulti("U", "username", "database user", "USER")
        .optmulti(
            "d",
            "dbname",
            "database name or connection string",
            "DBNAME",
        )
        .optflagmulti("q", "quiet", "suppress status messages")
        .optflagmulti("t", "tuples-only", "omit column names")
        .optflagmulti("A", "no-align", "unaligned output")
        .optflagmulti("", "csv", "CSV output")
        .optmulti("R", "record-separator", "record separator", "SEP")
        .optflagmulti("0", "record-separator-zero", "NUL between records")
        .optflagmulti("z", "field-separator-zero", "NUL between fields")
        .optmulti("F", "field-separator", "column separator", "SEP")
        .optflagmulti("", "help", "show help");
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
    if env::var_os("PGHOSTADDR").is_some_and(|s| !s.is_empty()) {
        return Err("PGHOSTADDR is unsupported. Specify PGHOST explicitly".into());
    }
    let mut pos = m.free.iter().cloned();
    let db = m.opt_strs("dbname").pop().or_else(|| pos.next());
    let user = m.opt_strs("username").pop().or_else(|| pos.next());
    let host = m.opt_strs("host").pop();
    let port = m.opt_strs("port").pop();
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
    let settings = Settings {
        db,
        user,
        host,
        port,
    };
    let last = |name: &str| m.opt_positions(name).last().copied();
    let csv = last("csv") > last("no-align");
    let unaligned = csv || m.opt_present("no-align");
    let separator = |name: &str, zero: &str, default: &str| {
        if last(zero) > last(name) {
            String::from("\0")
        } else {
            m.opt_strs(name).pop().unwrap_or_else(|| default.into())
        }
    };
    let mut ordered: Vec<_> = m
        .opt_strs_pos("command")
        .into_iter()
        .map(|(i, s)| (i, Action::Command(s)))
        .chain(
            m.opt_strs_pos("file")
                .into_iter()
                .map(|(i, s)| (i, Action::File(s))),
        )
        .collect();
    ordered.sort_by_key(|(i, _)| *i);
    let actions: Vec<_> = ordered.into_iter().map(|(_, a)| a).collect();
    let quiet = m.opt_present("quiet");
    let output = Output {
        file: None,
        title: String::new(),
        null: None,
        custom_separator: m.opt_present("field-separator") || m.opt_present("field-separator-zero"),
        footer: true,
        quiet,
        expanded: false,
        timing: false,
        hide_limits: quiet || !actions.is_empty() || (unaligned && !io::stdin().is_terminal()),
        tuples: m.opt_present("tuples-only"),
        unaligned,
        raw: unaligned && !io::stdout().is_terminal(),
        csv,
        separator: separator(
            "field-separator",
            "field-separator-zero",
            if unaligned { "|" } else { "\t" },
        ),
        record_separator: separator("record-separator", "record-separator-zero", "\n"),
    };
    let (vars, stop_on_error) = crate::variables::assignments(m.opt_strs("set"))?;
    Ok(Some(Invocation {
        settings,
        output,
        actions,
        vars,
        stop_on_error,
    }))
}

#[derive(Default)]
pub struct Settings {
    db: Option<String>,
    user: Option<String>,
    host: Option<String>,
    port: Option<String>,
}

pub fn is_dsn(value: &str) -> bool {
    value.contains('=') || value.starts_with("postgresql://") || value.starts_with("postgres://")
}

// Match pgx's search order. Choose the directory before connecting so a
// missing socket never redirects a connection to another server.
fn default_host() -> String {
    ["/var/run/postgresql", "/private/tmp", "/tmp"]
        .into_iter()
        .find(|dir| std::path::Path::new(dir).exists())
        .unwrap_or("localhost")
        .into()
}

impl Settings {
    pub fn from_dsn(dsn: &str) -> Self {
        Self {
            db: Some(dsn.into()),
            ..Self::default()
        }
    }
    pub fn resolve(&self, database: Option<&str>) -> Result<Config, String> {
        let port = self.port.clone();
        let user = self.user.clone();
        let (dsn, dbname) = match self.db.as_deref() {
            Some(s) if is_dsn(s) => (s, None),
            _ => ("", self.db.clone()),
        };
        let (dsn, name) = extract_parameter(dsn, "service").ok_or("invalid connection settings")?;
        let mut service = crate::service::load(name)?;
        let mut setting =
            |key: &str, variable: &str| service.remove(key).or_else(|| env::var(variable).ok());
        let defaults = [
            (
                "host",
                Some(
                    self.host
                        .clone()
                        .or_else(|| setting("host", "PGHOST"))
                        .filter(|h| !h.is_empty())
                        .unwrap_or_else(default_host),
                ),
            ),
            ("port", port.or_else(|| setting("port", "PGPORT"))),
            ("user", user.or_else(|| setting("user", "PGUSER"))),
            ("dbname", dbname.or_else(|| setting("dbname", "PGDATABASE"))),
            ("sslmode", setting("sslmode", "PGSSLMODE")),
            ("sslrootcert", setting("sslrootcert", "PGSSLROOTCERT")),
            ("sslnegotiation", service.remove("sslnegotiation")),
            ("application_name", service.remove("application_name")),
            ("connect_timeout", service.remove("connect_timeout")),
        ];
        let (dsn, passfile) =
            extract_parameter(&dsn, "passfile").ok_or("invalid connection settings")?;
        let passfile = passfile.or_else(|| service.remove("passfile"));
        let input = with_defaults(&dsn, &defaults);
        let mut cfg = Config::parse(&input).map_err(|_| "invalid connection settings")?;
        // Look up the password for the requested database, not the previous one.
        if let Some(name) = database {
            cfg = cfg.dbname(name)
        }
        if cfg.get_password().is_none_or(str::is_empty)
            && let Some(v) = service
                .remove("password")
                .or_else(|| env::var("PGPASSWORD").ok())
                .filter(|v| !v.is_empty())
                .or_else(|| crate::pgpass::lookup(&cfg, passfile))
        {
            cfg = cfg.password(v)
        }
        if cfg.get_options().is_none()
            && let Some(v) = service
                .remove("options")
                .or_else(|| env::var("PGOPTIONS").ok())
        {
            cfg = cfg.options(v)
        }

        Ok(cfg)
    }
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

// The driver does not accept service or passfile. Preserve the original spelling of
// every other parameter so the driver still handles connection settings.
fn extract_parameter(input: &str, parameter: &str) -> Option<(String, Option<String>)> {
    let mut extracted = None;
    if input.starts_with("postgresql://") || input.starts_with("postgres://") {
        let uri = input.split('#').next()?;
        let (base, query) = uri.split_once('?').unwrap_or((uri, ""));
        let mut kept = Vec::new();
        for pair in query.split('&').filter(|s| !s.is_empty()) {
            let (key, value) = pair.split_once('=')?;
            if percent_encoding::percent_decode_str(key).eq(parameter.bytes()) {
                for (i, _) in value.match_indices('%') {
                    if !value
                        .as_bytes()
                        .get(i + 1..i + 3)?
                        .iter()
                        .all(u8::is_ascii_hexdigit)
                    {
                        return None;
                    }
                }
                let decoded = percent_encoding::percent_decode_str(value)
                    .decode_utf8()
                    .ok()?;
                if decoded.contains('\0') {
                    return None;
                }
                extracted = Some(decoded.into_owned());
            } else {
                kept.push(pair);
            }
        }
        return Some((format!("{base}?{}", kept.join("&")), extracted));
    }

    let mut rest = input.trim();
    let mut kept = String::new();
    while !rest.is_empty() {
        let (key, value) = rest.split_once('=')?;
        let value = value.trim_ascii_start();
        let quoted = value.starts_with('\'');
        let mut chars = value.strip_prefix('\'').unwrap_or(value).chars();
        let mut decoded = String::new();
        let selected = key.trim_ascii_end() == parameter;
        loop {
            let ch = match chars.next() {
                None if quoted => return None,
                None => break,
                Some('\'') if quoted => break,
                Some(c) if !quoted && c.is_ascii_whitespace() => break,
                Some('\\') => chars.next()?,
                Some(c) => c,
            };
            if selected {
                decoded.push(ch);
            }
        }
        if selected {
            extracted = Some(decoded);
        } else {
            kept.push_str(&rest[..rest.len() - chars.as_str().len()]);
            kept.push(' ');
        }
        rest = chars.as_str().trim_ascii_start();
    }
    Some((kept, extracted))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn extract_passfile(input: &str) -> Option<(String, Option<String>)> {
        extract_parameter(input, "passfile")
    }

    #[test]
    fn passfile_preserves_other_parameters() {
        let (dsn, path) =
            extract_passfile(r"dbname='db passfile=other' passfile = 'dir\'s\\file' user=someone")
                .unwrap();
        assert_eq!(path.as_deref(), Some(r"dir's\file"));
        let cfg = Config::parse(&dsn).unwrap();
        assert_eq!(cfg.get_dbname(), "db passfile=other");
        assert_eq!(cfg.get_user(), "someone");
        let (dsn, path) =
            extract_passfile("postgres://localhost/db?user=u&passfile=a%26b%3Dc&port=5433")
                .unwrap();
        assert_eq!(path.as_deref(), Some("a&b=c"));
        assert_eq!(dsn, "postgres://localhost/db?user=u&port=5433");
    }

    #[test]
    fn reject_invalid_passfile() {
        for input in [
            "passfile='unterminated",
            "passfile=path\\",
            "postgres:///db?passfile=%zz",
            "postgres:///db?passfile=%00",
        ] {
            assert!(extract_passfile(input).is_none());
        }
    }
}
