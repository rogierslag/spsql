use std::{collections::HashMap, env, fs, path::PathBuf};

type Settings = HashMap<String, String>;

pub fn load(name: Option<String>) -> Result<Settings, &'static str> {
    let name = match name {
        Some(name) => name,
        None => match env::var("PGSERVICE") {
            Ok(name) if name.is_empty() => return Ok(Settings::new()),
            Ok(name) => name,
            Err(env::VarError::NotPresent) => return Ok(Settings::new()),
            Err(_) => return Err("invalid PGSERVICE"),
        },
    };
    if name.is_empty() {
        return Err("empty service name");
    }
    // Match pgx. Only look in PGSYSCONFDIR when the default user file
    // is absent. Never replace an explicitly selected file.
    let path = env::var_os("PGSERVICEFILE")
        .filter(|p| !p.is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            env::home_dir()
                .map(|dir| dir.join(".pg_service.conf"))
                .filter(|path| path.try_exists().unwrap_or(true))
        })
        .or_else(|| {
            env::var_os("PGSYSCONFDIR")
                .filter(|p| !p.is_empty())
                .map(|dir| PathBuf::from(dir).join("pg_service.conf"))
        })
        .ok_or("PostgreSQL service file not found")?;
    let contents = fs::read_to_string(path).map_err(|_| "cannot read PostgreSQL service file")?;
    parse(&contents, &name)?.ok_or("PostgreSQL service not found")
}

fn parse(contents: &str, name: &str) -> Result<Option<Settings>, &'static str> {
    let mut selected = false;
    let mut settings = Settings::new();
    for line in contents.lines().map(str::trim) {
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some(header) = line.strip_prefix('[') {
            if selected {
                break;
            }
            selected = header.strip_suffix(']').ok_or("invalid service header")? == name;
        } else if selected {
            let (key, value) = line.split_once('=').ok_or("invalid service entry")?;
            let key = key.trim();
            if !matches!(
                key,
                "host"
                    | "hostaddr"
                    | "port"
                    | "user"
                    | "dbname"
                    | "password"
                    | "passfile"
                    | "sslmode"
                    | "sslrootcert"
                    | "sslnegotiation"
                    | "options"
                    | "application_name"
                    | "connect_timeout"
            ) {
                return Err("unsupported PostgreSQL service option");
            }
            if value.trim().is_empty()
                || value.contains('\0')
                || settings.insert(key.into(), value.trim().into()).is_some()
            {
                return Err("invalid or duplicate PostgreSQL service setting");
            }
        }
    }
    Ok(selected.then_some(settings))
}
