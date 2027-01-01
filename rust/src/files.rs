use crate::options::Output;
use bytes::BytesMut;
use postgres_protocol::message::frontend;
use regex_lite::Regex;
use std::{
    fs::{File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::OpenOptionsExt,
    sync::{
        LazyLock,
        atomic::{AtomicBool, Ordering},
    },
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub fn local_path(arg: &str) -> Result<&std::path::Path> {
    let path = if let Some(path) = arg.strip_prefix('\'').and_then(|s| s.strip_suffix('\'')) {
        path
    } else if arg.contains(' ') {
        return Err("quote filenames containing spaces".into());
    } else {
        arg
    };
    if path.trim().is_empty()
        || path == "-"
        || !path
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_./+ -".contains(&c))
    {
        return Err("expected a local filename".into());
    }
    Ok(std::path::Path::new(path))
}

fn local_file(arg: &str, input: bool) -> Result<File> {
    let path = local_path(arg)?;
    if !input {
        return Ok(OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(path)?);
    }
    open_input(path)
}

pub fn open_input(path: &std::path::Path) -> Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(path)?;
    if !file.metadata()?.is_file() {
        return Err("expected a regular file".into());
    }
    Ok(file)
}

impl Output {
    pub fn writer(&self) -> Box<dyn Write + '_> {
        match &self.file {
            Some(file) => Box::new(file),
            None => Box::new(io::stdout().lock()),
        }
    }
    pub fn file_command(&mut self, cmd: &str, arg: &str, sql: &str) -> Result<()> {
        if matches!(cmd, r"\w" | r"\write") {
            if sql.is_empty() {
                return Err("query buffer is empty".into());
            }
            let mut file = local_file(arg, false)?;
            file.write_all(sql.as_bytes())?;
            file.sync_all()?;
        } else {
            let next = if arg.is_empty() {
                None
            } else {
                Some(local_file(arg, false)?)
            };
            if let Some(old) = std::mem::replace(&mut self.file, next) {
                old.sync_all()?
            }
        }
        Ok(())
    }
}

// Ensure the query cannot close the outer parentheses and supply a
// different COPY destination. Exclude comments and ambiguous quoting.
fn enclosed(query: &str) -> bool {
    if query.contains(['$', '\\', ';', '\r', '\n']) || query.contains("--") || query.contains("/*")
    {
        return false;
    }
    let mut depth = 0;
    let mut quote = None;
    for (i, c) in query.char_indices() {
        if let Some(q) = quote {
            if c == q {
                quote = None
            }
            continue;
        }
        match c {
            '\'' | '"' => quote = Some(c),
            '(' => depth += 1,
            ')' => {
                depth -= 1;
                if depth == 0 && i + 1 != query.len() {
                    return false;
                }
            }
            _ => (),
        }
    }
    depth == 0 && quote.is_none()
}

pub struct Transfer {
    pub sql: String,
    pub input: bool,
    file: Option<File>,
    error: Option<io::Error>,
}
impl Transfer {
    pub fn parse(arg: &str) -> Result<Self> {
        static COPY: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(include_str!("../../go/copy.regex").trim()).unwrap());
        if !arg.is_ascii() || arg.contains('`') {
            return Err("unsupported COPY arguments".into());
        }
        let m = COPY.captures(arg).ok_or("unsupported COPY arguments")?;
        let input = m[2].eq_ignore_ascii_case("from");
        if m[1].starts_with('(') && (input || !enclosed(&m[1])) {
            return Err("expected a single parenthesized query for export".into());
        }
        let mut sql = format!(
            "COPY {} {}",
            &m[1],
            if input { "FROM STDIN" } else { "TO STDOUT" }
        );
        if let Some(options) = m.get(4) {
            sql.push_str(
                if options.as_str().to_ascii_uppercase().contains("HEADER") {
                    " WITH (FORMAT CSV, HEADER)"
                } else {
                    " WITH (FORMAT CSV)"
                },
            )
        }
        let file = match m[3].to_ascii_lowercase().as_str() {
            "stdout" if !input => None,
            "stdin" | "stdout" | "program" => return Err("expected a local filename".into()),
            _ => Some(local_file(&m[3], input)?),
        };
        Ok(Self {
            sql,
            input,
            file,
            error: None,
        })
    }
    pub fn receive(&mut self, data: &[u8]) {
        if self.error.is_none() && !INTERRUPTED.load(Ordering::Relaxed) {
            self.error = match &mut self.file {
                Some(file) => file.write_all(data),
                None => io::stdout().write_all(data),
            }
            .err()
        }
    }
    pub fn send(&mut self, socket: &mut dyn Write) -> io::Result<()> {
        let file = self.file.as_mut().unwrap();
        let mut data = [0; 65536];
        let mut buf = BytesMut::new();
        loop {
            buf.clear();
            if INTERRUPTED.load(Ordering::Relaxed) {
                frontend::copy_fail("import cancelled", &mut buf)?;
                break;
            }
            match file.read(&mut data) {
                Ok(0) => {
                    frontend::copy_done(&mut buf);
                    break;
                }
                Ok(n) => {
                    frontend::CopyData::new(&data[..n])?.write(&mut buf);
                    socket.write_all(&buf)?
                }
                Err(e) => {
                    self.error = Some(e);
                    frontend::copy_fail("local read failed", &mut buf)?;
                    break;
                }
            }
        }
        frontend::sync(&mut buf);
        socket.write_all(&buf)?;
        socket.flush()
    }
    pub fn finish(&mut self) -> io::Result<()> {
        if let Some(e) = self.error.take() {
            return Err(e);
        }
        if INTERRUPTED.load(Ordering::Relaxed) {
            return Err(io::Error::other("COPY cancelled"));
        }
        if !self.input {
            match &self.file {
                Some(file) => file.sync_all()?,
                None => io::stdout().flush()?,
            }
        }
        Ok(())
    }
}

static INTERRUPTED: AtomicBool = AtomicBool::new(false);
extern "C" fn interrupt(_: libc::c_int) {
    INTERRUPTED.store(true, Ordering::Relaxed)
}

// Only intercept SIGINT during COPY. The editor owns it at the prompt.
pub struct Interrupt(libc::sigaction);
impl Interrupt {
    pub fn interrupted(&self) -> bool {
        INTERRUPTED.load(Ordering::Relaxed)
    }

    pub fn install() -> io::Result<Self> {
        INTERRUPTED.store(false, Ordering::Relaxed);
        // SAFETY: initialize the mask and save the previous action for Drop.
        // The handler only performs an atomic store.
        unsafe {
            let mut action: libc::sigaction = std::mem::zeroed();
            let mut old = std::mem::zeroed();
            action.sa_sigaction = interrupt as *const () as libc::sighandler_t;
            action.sa_flags = libc::SA_RESTART;
            libc::sigemptyset(&mut action.sa_mask);
            if libc::sigaction(libc::SIGINT, &action, &mut old) != 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(Self(old))
        }
    }
}
impl Drop for Interrupt {
    fn drop(&mut self) {
        // SAFETY: install returned the previous action for this signal.
        unsafe {
            libc::sigaction(libc::SIGINT, &self.0, std::ptr::null_mut());
        }
    }
}
