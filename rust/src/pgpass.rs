use postgres_client::{Config, Host};
use std::{
    env,
    fs::File,
    io::{BufRead, BufReader},
    os::unix::{ffi::OsStrExt, fs::PermissionsExt},
    path::PathBuf,
};

pub fn lookup(cfg: &Config, passfile: Option<String>) -> Option<String> {
    let path = passfile
        .map(Into::into)
        .or_else(|| env::var_os("PGPASSFILE"))
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .or_else(|| env::home_dir().map(|home| home.join(".pgpass")))?;
    // Avoid blocking on a named pipe. Check permissions on the opened file.
    if !path.is_file() {
        return None;
    }
    let file = File::open(path).ok()?;
    let metadata = file.metadata().ok()?;
    if !metadata.is_file() || metadata.permissions().mode() & 0o077 != 0 {
        eprintln!("Ignoring password file. Use a regular file with permissions 0600.");
        return None;
    }
    let host = match cfg.get_host() {
        Host::Tcp(name) => name.as_bytes(),
        Host::Unix(dir) if dir == std::path::Path::new(crate::options::default_host()) => {
            b"localhost"
        }
        Host::Unix(dir) => dir.as_os_str().as_bytes(),
    };
    let port = cfg.get_port().to_string();
    let fields = [
        host,
        port.as_bytes(),
        cfg.get_dbname().as_bytes(),
        cfg.get_user().as_bytes(),
    ];
    for line in BufReader::new(file).split(b'\n') {
        let line = line.ok()?;
        if let Some(password) = matching_password(line.strip_suffix(b"\r").unwrap_or(&line), fields)
        {
            return String::from_utf8(password).ok();
        }
    }
    None
}

fn matching_password(mut line: &[u8], fields: [&[u8]; 4]) -> Option<Vec<u8>> {
    if line.starts_with(b"#") {
        return None;
    }
    for field in fields {
        if let Some(rest) = line.strip_prefix(b"*:") {
            line = rest;
            continue;
        }
        for byte in field {
            if line.starts_with(b":") {
                return None;
            }
            line = line
                .strip_prefix(b"\\")
                .unwrap_or(line)
                .strip_prefix(&[*byte])?;
        }
        line = line.strip_prefix(b":")?;
    }
    let mut password = Vec::new();
    let mut bytes = line.iter().copied();
    while let Some(byte) = bytes.next() {
        password.push(if byte == b'\\' {
            bytes.next().unwrap_or(byte)
        } else {
            byte
        });
    }
    Some(password)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escaped_fields_and_wildcards() {
        let fields: [&[u8]; 4] = [b"::1", b"5432", br"db\name", b"user"];
        assert_eq!(
            matching_password(br"\:\:1:*:db\\name:user:a\:b\\c", fields),
            Some(br"a:b\c".to_vec())
        );
        for line in [
            b"#*:*:*:*:x".as_slice(),
            b"*:*:*:*",
            b"*:*:*:other:x",
            br"\*:*:*:*:x",
        ] {
            assert_eq!(matching_password(line, fields), None);
        }
    }
}
