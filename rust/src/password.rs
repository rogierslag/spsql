use crate::{db::Connection, files::Interrupt, scan::Scanner, wire::Request};
use base64::prelude::*;
use ring::{
    digest, hmac, pbkdf2,
    rand::{SecureRandom, SystemRandom},
};
use std::{
    io::{self, Write},
    num::NonZeroU32,
};

const SETTINGS: &str = "SELECT current_user, pg_catalog.current_setting('password_encryption'),
 COALESCE(pg_catalog.current_setting('scram_iterations', true), '4096'),
 pg_catalog.current_setting('max_identifier_length')";

struct Terminal {
    fd: libc::c_int,
    saved: libc::termios,
    active: bool,
}
impl Terminal {
    fn raw(fd: libc::c_int) -> io::Result<Self> {
        // SAFETY: tcgetattr initializes the saved state before we copy it.
        unsafe {
            let mut saved = std::mem::zeroed();
            if libc::tcgetattr(fd, &mut saved) != 0 {
                return Err(io::Error::last_os_error());
            }
            let mut raw = saved;
            libc::cfmakeraw(&mut raw);
            if libc::tcsetattr(fd, libc::TCSANOW, &raw) != 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(Self {
                fd,
                saved,
                active: true,
            })
        }
    }
    fn restore(&mut self) -> io::Result<()> {
        // SAFETY: the saved settings came from the same terminal.
        if unsafe { libc::tcsetattr(self.fd, libc::TCSANOW, &self.saved) } != 0 {
            return Err(io::Error::last_os_error());
        }
        self.active = false;
        Ok(())
    }
}
impl Drop for Terminal {
    fn drop(&mut self) {
        if self.active {
            let _ = self.restore();
        }
    }
}

// Read directly from the terminal so neither value enters the line editor.
fn secret(fd: libc::c_int, interrupt: &Interrupt, prompt: &str) -> Option<String> {
    write!(io::stderr(), "{prompt}").ok()?;
    let mut value = Vec::new();
    let mut poll_fd = libc::pollfd {
        fd,
        events: libc::POLLIN,
        revents: 0,
    };
    while !interrupt.interrupted() {
        // SAFETY: one valid descriptor. Bound the wait to observe SIGINT.
        match unsafe { libc::poll(&mut poll_fd, 1, 100) } {
            0 => continue,
            1 => (),
            _ => return None,
        }
        let mut b = [0u8];
        // SAFETY: read one byte into a one-byte buffer. Buffered stdin can
        // consume more bytes than poll will subsequently report.
        if unsafe { libc::read(fd, b.as_mut_ptr().cast(), 1) } != 1 {
            return None;
        }
        match b[0] {
            3 | 4 => return None,
            b'\r' | b'\n' => return String::from_utf8(value).ok().filter(|v| !v.is_empty()),
            8 | 127 => while value.pop().is_some_and(|b| b & 0xc0 == 0x80) {},
            c => value.push(c),
        }
    }
    None
}

pub fn login_password() -> io::Result<Option<String>> {
    use std::{io::IsTerminal, os::fd::AsRawFd};
    let tty = if io::stdin().is_terminal() {
        None
    } else {
        let Ok(file) = std::fs::File::open("/dev/tty") else {
            return Ok(None);
        };
        Some(file)
    };
    let fd = tty.as_ref().map_or(0, AsRawFd::as_raw_fd);
    let interrupt = Interrupt::install()?;
    let mut terminal = Terminal::raw(fd)?;
    let password = secret(fd, &interrupt, "Password: ");
    terminal.restore()?;
    eprintln!();
    Ok(password)
}

fn new_password() -> io::Result<Option<String>> {
    let interrupt = Interrupt::install()?;
    let mut terminal = Terminal::raw(0)?;
    let password = secret(0, &interrupt, "New password: ").filter(|first| {
        secret(0, &interrupt, "\r\nRepeat password: ").as_ref() == Some(first)
            && !interrupt.interrupted()
    });
    terminal.restore()?;
    eprintln!();
    Ok(password)
}

fn verifier(password: &str, iterations: NonZeroU32) -> Option<String> {
    let prepared = stringprep::saslprep(password).ok()?;
    if prepared.is_empty() {
        return None;
    }
    let mut salt = [0; 16];
    SystemRandom::new().fill(&mut salt).ok()?;
    let mut salted = [0; 32];
    pbkdf2::derive(
        pbkdf2::PBKDF2_HMAC_SHA256,
        iterations,
        &salt,
        prepared.as_bytes(),
        &mut salted,
    );
    let key = hmac::Key::new(hmac::HMAC_SHA256, &salted);
    let stored = digest::digest(&digest::SHA256, hmac::sign(&key, b"Client Key").as_ref());
    let server = hmac::sign(&key, b"Server Key");
    let b64 = BASE64_STANDARD;
    Some(format!(
        "SCRAM-SHA-256${iterations}:{}${}:{}",
        b64.encode(salt),
        b64.encode(stored.as_ref()),
        b64.encode(server.as_ref())
    ))
}

pub fn change(db: &mut Connection, arg: &str) -> Result<(), Box<dyn std::error::Error>> {
    if !arg.is_empty()
        && !regex_lite::Regex::new(r#"^([a-zA-Z_][a-zA-Z_0-9$]*|"([^"]|"")+")$"#)?.is_match(arg)
    {
        eprintln!("Refused. Expected one role name.");
        return Ok(());
    }
    let Some(row) = db.capture(SETTINGS, false)? else {
        db.failed = true;
        return Ok(());
    };
    let [Some(current), Some(method), Some(count), Some(limit)] = row.values.as_slice() else {
        return Err("unexpected password settings response".into());
    };
    if row.rows != 1 || db.state() != "TX" {
        return Err("unexpected password settings response".into());
    }
    let role = if arg.is_empty() {
        current.clone()
    } else if arg.starts_with('"') {
        arg[1..arg.len() - 1].replace("\"\"", "\"")
    } else {
        arg.to_owned()
    };
    let iterations = count.parse::<NonZeroU32>()?;
    if role.len() > limit.parse()?
        || method != "scram-sha-256"
        || !(4096..=1_000_000).contains(&iterations.get())
    {
        eprintln!("Refused. Unsupported role or SCRAM settings.");
        return Ok(());
    }
    let Some(hash) = new_password()?.and_then(|p| verifier(&p, iterations)) else {
        eprintln!("Password change cancelled.");
        return Ok(());
    };
    let sql = format!(
        "ALTER ROLE \"{}\" PASSWORD '{hash}'",
        role.replace('"', "\"\"")
    );
    let mut check = Scanner::default();
    check.feed(&sql);
    if !check.allowed() || check.open() {
        return Err("invalid password request".into());
    }
    db.request(&sql, &[], Request::Password)
        .map_err(|_| "session stopped during password change")?;
    Ok(())
}
