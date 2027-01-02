// postgres-client's blocking query API collects a Vec<Row>. Use its startup
// state machine for authentication and TLS, then read text rows one at a time.
use bytes::BytesMut;
use fallible_iterator::FallibleIterator;
use postgres_client::{
    Config, Host, TxStatus,
    conn::{ConnCore, StepOutput},
    tls::build_client_config,
};
use postgres_protocol::message::{backend::Message, frontend};
use rustls::{ClientConnection, StreamOwned};
use std::{
    io::{self, Read, Write},
    net::{IpAddr, SocketAddr, TcpStream, ToSocketAddrs},
    os::unix::net::UnixStream,
    time::{Duration, Instant},
};

#[derive(Clone, Copy, PartialEq)]
pub enum Request<'a> {
    Execute,
    Crosstab,
    Describe,
    Prepare(&'a str),
    Named(&'a str),
    Close(&'a str),
    Internal,
    Password,
}

pub enum Capture<'a> {
    Completion(&'a mut Vec<String>),
    Variables(&'a mut crate::variables::Capture),
    Pivot(&'a mut crate::crosstab::Crosstab),
}

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

trait Socket: Read + Write {
    fn timeout(&self, time: Option<Duration>) -> io::Result<()>;
}
impl Socket for TcpStream {
    fn timeout(&self, time: Option<Duration>) -> io::Result<()> {
        self.set_read_timeout(time)?;
        self.set_write_timeout(time)
    }
}
impl Socket for UnixStream {
    fn timeout(&self, time: Option<Duration>) -> io::Result<()> {
        self.set_read_timeout(time)?;
        self.set_write_timeout(time)
    }
}
impl Socket for StreamOwned<ClientConnection, Box<dyn Socket>> {
    fn timeout(&self, time: Option<Duration>) -> io::Result<()> {
        self.sock.timeout(time)
    }
}

#[derive(Clone)]
pub struct Cancel {
    token: Option<postgres_client::CancelToken>,
    peer: Option<std::net::SocketAddr>,
    tls: Option<(std::sync::Arc<rustls::ClientConfig>, String, bool)>,
}
impl Cancel {
    // The driver's cancel_blocking always uses plaintext and resolves DNS again.
    pub fn send(&self) -> Result<()> {
        let token = self.token.as_ref().ok_or("no cancellation key")?;
        let Some(peer) = self.peer else {
            return Ok(token.cancel_blocking()?);
        };
        let timeout = Duration::from_secs(5);
        let mut socket: Box<dyn Socket> = Box::new(TcpStream::connect_timeout(&peer, timeout)?);
        socket.timeout(Some(timeout))?;
        let mut frame = BytesMut::new();
        if let Some((config, name, direct)) = &self.tls {
            if !direct {
                frontend::ssl_request(&mut frame);
                socket.write_all(&frame)?;
                frame.clear();
                let mut reply = [0];
                socket.read_exact(&mut reply)?;
                if reply != *b"S" {
                    return Err("TLS refused".into());
                }
            }
            let mut tls = ClientConnection::new(config.clone(), name.clone().try_into()?)?;
            tls.complete_io(&mut socket)?;
            if *direct && tls.alpn_protocol() != Some(b"postgresql") {
                return Err("missing PostgreSQL ALPN".into());
            }
            socket = Box::new(StreamOwned::new(tls, socket));
        }
        token.encode_frame(&mut frame);
        socket.write_all(&frame)?;
        socket.flush()?;
        // PostgreSQL closes the cancel socket after processing the request.
        let _ = socket.read(&mut [0]);
        Ok(())
    }
}
fn connect(cfg: &Config, address: Option<IpAddr>) -> Result<(Box<dyn Socket>, Option<SocketAddr>)> {
    match cfg.get_host() {
        Host::Unix(dir) => {
            let path = dir.join(format!(".s.PGSQL.{}", cfg.get_port()));
            let stream = UnixStream::connect(&path).map_err(|err| {
                io::Error::new(
                    err.kind(),
                    format!("connection to socket {} failed: {err}", path.display()),
                )
            })?;
            Ok((Box::new(stream), None))
        }
        Host::Tcp(host) => {
            let mut last = io::Error::other("no addresses for host");
            let addresses = match address {
                Some(ip) => vec![SocketAddr::new(ip, cfg.get_port())],
                None => (host.as_str(), cfg.get_port()).to_socket_addrs()?.collect(),
            };
            for addr in addresses {
                let stream = match cfg.get_connect_timeout() {
                    Duration::MAX => TcpStream::connect(addr),
                    timeout => TcpStream::connect_timeout(&addr, timeout),
                };
                match stream {
                    Ok(stream) => {
                        stream.set_nodelay(true)?;
                        return Ok((Box::new(stream), Some(addr)));
                    }
                    Err(e) => last = e,
                }
            }
            Err(last.into())
        }
    }
}

pub struct Wire {
    pub cancel: Cancel,
    socket: Box<dyn Socket>,
    buffer: BytesMut,
    pub status: TxStatus,
    pub last_error: String,
}

fn check_setting(name: &str, value: &str) -> Result<()> {
    match (name, value) {
        ("standard_conforming_strings", "on") | ("client_encoding", "UTF8") => Ok(()),
        ("standard_conforming_strings", _) | ("client_encoding", _) => {
            Err("requires UTF8 and standard_conforming_strings=on".into())
        }
        _ => Ok(()),
    }
}

impl Wire {
    pub fn open(cfg: Config, address: Option<IpAddr>) -> Result<Self> {
        let (mut socket, peer) = connect(&cfg, address)?;
        let mut cancel_tls = None;
        let timeout = cfg.get_connect_timeout();
        let mut core = ConnCore::new(cfg)?;
        let start = Instant::now();
        core.start(Duration::ZERO);
        loop {
            if timeout != Duration::MAX {
                socket.timeout(Some(
                    timeout
                        .checked_sub(start.elapsed())
                        .ok_or("connection timed out")?,
                ))?;
            }
            match core.poll_step(start.elapsed()) {
                StepOutput::Write => {
                    let data = core.write_buf();
                    socket.write_all(data)?;
                    socket.flush()?;
                    core.consume_written(data.len());
                }
                StepOutput::Read => {
                    let mut buf = [0; 8192];
                    let n = socket.read(&mut buf)?;
                    if n == 0 {
                        return Err("connection closed during authentication".into());
                    }
                    core.read_buf_mut().extend_from_slice(&buf[..n]);
                    core.on_read(n);
                }
                StepOutput::StartTls {
                    server_name,
                    direct,
                } => {
                    let config = build_client_config(core.config())?;
                    cancel_tls = Some((config.clone(), server_name.clone(), direct));
                    let mut tls = ClientConnection::new(config, server_name.try_into()?)?;
                    tls.complete_io(&mut socket)?;
                    core.on_tls_established(tls.alpn_protocol());
                    socket = Box::new(StreamOwned::new(tls, socket));
                }
                StepOutput::Closed => {
                    return Err(core
                        .take_error()
                        .unwrap_or(postgres_client::Error::Closed)
                        .into());
                }
                StepOutput::Ready => break,
            }
        }
        socket.timeout(None)?;
        for name in ["standard_conforming_strings", "client_encoding"] {
            check_setting(
                name,
                core.server_params()
                    .get(name)
                    .ok_or("missing PostgreSQL parameter")?,
            )?;
        }
        Ok(Self {
            cancel: Cancel {
                token: core.cancel_token(),
                peer,
                tls: cancel_tls,
            },
            socket,
            buffer: core.read_buf_mut().split(),
            status: core.tx_status(),
            last_error: "No previous error.".into(),
        })
    }

    fn receive(&mut self) -> Result<Message> {
        loop {
            if let Some(msg) = Message::parse(&mut self.buffer)? {
                return Ok(msg);
            }
            let mut buf = [0; 16384];
            let n = self.socket.read(&mut buf)?;
            if n == 0 {
                return Err("connection closed".into());
            }
            self.buffer.extend_from_slice(&buf[..n]);
        }
    }

    // A SQL error still requires draining to ReadyForQuery. A transport or
    // protocol error instead ends the session without retrying the command.
    pub fn execute(
        &mut self,
        sql: &str,
        params: &[String],
        format: &crate::options::Output,
        request: Request<'_>,
    ) -> Result<Option<String>> {
        self.exchange(sql, params, format, request, None, None)
    }
    pub fn exchange(
        &mut self,
        sql: &str,
        params: &[String],
        format: &crate::options::Output,
        request: Request<'_>,
        mut copy: Option<&mut crate::files::Transfer>,
        mut capture: Option<Capture<'_>>,
    ) -> Result<Option<String>> {
        let mut buf = BytesMut::new();
        let describe = request == Request::Describe;
        match request {
            Request::Prepare(name) => frontend::parse(name, sql, [], &mut buf)?,
            Request::Close(name) => frontend::close(b'S', name, &mut buf)?,
            Request::Describe => {
                frontend::parse("", sql, [], &mut buf)?;
                frontend::describe(b'S', "", &mut buf)?;
            }
            Request::Execute
            | Request::Password
            | Request::Crosstab
            | Request::Internal
            | Request::Named(_) => {
                let name = if let Request::Named(name) = request {
                    name
                } else {
                    frontend::parse("", sql, [], &mut buf)?;
                    ""
                };
                frontend::bind(
                    "",
                    name,
                    [],
                    params,
                    |value, buf| {
                        buf.extend_from_slice(value.as_bytes());
                        Ok(postgres_protocol::IsNull::No)
                    },
                    [],
                    &mut buf,
                )
                .map_err(|_| "could not encode Bind")?;
                frontend::describe(b'P', "", &mut buf)?;
                frontend::execute("", 0, &mut buf)?;
            }
        }
        // COPY FROM needs Sync after CopyDone or CopyFail. If Parse or
        // Bind fails we must still send Sync to recover the connection.
        let mut sync_pending = copy.as_ref().is_some_and(|t| t.input);
        if sync_pending {
            frontend::flush(&mut buf)
        } else {
            frontend::sync(&mut buf)
        }
        self.socket.write_all(&buf)?;
        self.socket.flush()?;
        let mut out = io::BufWriter::new(format.writer());
        let mut tag = None;
        let hidden = matches!(capture, Some(Capture::Variables(_)))
            || copy.is_some()
            || request == Request::Internal
            || format.hide_limits && sql == crate::TRANSACTION_LIMITS;
        let mut rows = 0;
        let mut names = Vec::new();
        let mut values = Vec::new();
        let mut has_fields = false;
        let csv = format.csv && !format.expanded;
        let separator = if csv { "," } else { &format.separator };
        // A custom -R goes between records. Only -0 also changes the final newline.
        let custom =
            format.unaligned && !format.expanded && !csv && format.record_separator != "\n";
        let mut pending_record = false;
        let field_text = |out: &mut dyn Write, text: &str| -> io::Result<()> {
            let raw = format.raw || (format.file.is_some() && format.unaligned);
            if csv {
                let escaped;
                let text = if raw {
                    text
                } else {
                    // Preserve CSV punctuation while escaping terminal controls.
                    escaped = crate::local::escape_controls(text);
                    &escaped
                };
                if text == r"\." || text.contains([',', '"', '\r', '\n']) {
                    write!(out, "\"{}\"", text.replace('"', "\"\""))
                } else {
                    out.write_all(text.as_bytes())
                }
            } else if raw {
                out.write_all(text.as_bytes())
            } else {
                for c in text.chars() {
                    match c {
                        '\'' => write!(out, "'")?,
                        '\t' | '\n' | '\r' => write!(out, "{}", c.escape_debug())?,
                        c if !format.unaligned && c.is_control() => {
                            if c.is_ascii() {
                                write!(out, "\\x{:02X}", c as u32)?
                            } else {
                                write!(out, "\\u{:04X}", c as u32)?
                            }
                        }
                        _ => write!(out, "{}", c.escape_debug())?,
                    }
                }
                Ok(())
            }
        };
        loop {
            match self.receive()? {
                Message::ParameterDescription(_) if describe => (),
                Message::NoData if describe => tag = Some(String::new()),
                Message::RowDescription(row) if describe => {
                    let mut fields = row.fields();
                    while let Some(field) = fields.next()? {
                        let i = names.len();
                        names.push(field.name().to_owned());
                        values.push(format!(
                            "({i}, ${}::text, {}::oid, {})",
                            i + 1,
                            field.type_oid(),
                            field.type_modifier()
                        ));
                    }
                    tag = Some(String::new());
                }
                Message::RowDescription(row) => {
                    if let Some(Capture::Pivot(pivot)) = capture.as_mut() {
                        let mut fields = row.fields();
                        if let Some(first) = fields.next()?
                            && fields.count()? == 2
                        {
                            pivot.header(first.name());
                        } else {
                            pivot.problem = Some("crosstab requires exactly three columns");
                        }
                        continue;
                    }
                    if let Some(Capture::Variables(rowset)) = capture.as_mut() {
                        let mut fields = row.fields();
                        while let Some(field) = fields.next()? {
                            rowset.names.push(field.name().to_owned());
                        }
                        continue;
                    }
                    has_fields = true;
                    names.clear();
                    if !hidden && !format.tuples && !csv && !format.title.is_empty() {
                        writeln!(out, "{}", format.title)?;
                    }
                    if hidden || (format.tuples && !format.expanded) {
                        continue;
                    }
                    let mut fields = row.fields();
                    let mut first = true;
                    while let Some(field) = fields.next()? {
                        if format.expanded {
                            names.push(field.name().to_owned());
                            continue;
                        }
                        if !first {
                            out.write_all(separator.as_bytes())?
                        }
                        first = false;
                        field_text(&mut out, field.name())?;
                    }
                    if custom {
                        pending_record = true;
                    } else if !format.expanded {
                        writeln!(out)?;
                    }
                }
                Message::DataRow(row) => {
                    if let Some(Capture::Completion(words)) = capture.as_mut() {
                        let range = row.ranges().next()?.flatten().ok_or("missing completion")?;
                        words.push(std::str::from_utf8(&row.buffer()[range])?.to_owned());
                        continue;
                    }
                    if let Some(Capture::Pivot(pivot)) = capture.as_mut() {
                        // Keep reading through ReadyForQuery even after a local limit.
                        if pivot.problem.is_none() {
                            let mut ranges = row.ranges();
                            let mut values = [None; 3];
                            for value in &mut values {
                                if let Some(range) =
                                    ranges.next()?.ok_or("missing crosstab field")?
                                {
                                    *value = Some(std::str::from_utf8(&row.buffer()[range])?);
                                }
                            }
                            pivot.add(values);
                        }
                        continue;
                    }
                    if let Some(Capture::Variables(rowset)) = capture.as_mut() {
                        rowset.rows += 1;
                        if rowset.rows == 1 {
                            let mut ranges = row.ranges();
                            while let Some(value) = ranges.next()? {
                                rowset.values.push(
                                    value
                                        .map(|range| {
                                            std::str::from_utf8(&row.buffer()[range])
                                                .map(str::to_owned)
                                        })
                                        .transpose()?,
                                );
                            }
                        }
                        continue;
                    }
                    if hidden {
                        continue;
                    }
                    rows += 1;
                    if format.expanded && !format.tuples {
                        writeln!(out, "-[ RECORD {rows} ]-")?;
                    }
                    let mut names = names.iter();
                    let mut ranges = row.ranges();
                    let mut first = true;
                    while let Some(value) = ranges.next()? {
                        if first && pending_record {
                            out.write_all(format.record_separator.as_bytes())?;
                        }
                        if format.expanded {
                            if !first {
                                writeln!(out)?;
                            }
                            field_text(&mut out, names.next().ok_or("missing column name")?)?;
                            write!(out, " | ")?;
                        } else if !first {
                            out.write_all(separator.as_bytes())?
                        }
                        first = false;
                        match value {
                            None => field_text(&mut out, format.null_text())?,
                            Some(range) => {
                                field_text(&mut out, std::str::from_utf8(&row.buffer()[range])?)?
                            }
                        }
                    }
                    if custom {
                        pending_record |= !first;
                    } else if !first || !format.unaligned {
                        writeln!(out)?;
                    }
                }
                Message::CommandComplete(done) => {
                    tag = Some(done.tag()?.to_owned());
                    if let Some(Capture::Pivot(pivot)) = capture.as_mut() {
                        has_fields = true;
                        let mut show_title = !format.tuples && !csv && !format.title.is_empty();
                        rows = pivot.render(format, |line| {
                            if show_title {
                                writeln!(out, "{}", format.title)?;
                                show_title = false;
                            }
                            if pending_record {
                                out.write_all(format.record_separator.as_bytes())?;
                            }
                            for (i, text) in line.iter().enumerate() {
                                if i > 0 {
                                    out.write_all(separator.as_bytes())?;
                                }
                                field_text(&mut out, text)?;
                            }
                            if custom {
                                pending_record = true;
                            } else {
                                writeln!(out)?;
                            }
                            Ok(())
                        })?;
                        if pivot.problem.is_some() {
                            continue;
                        }
                    }
                    if !hidden && has_fields && format.unaligned {
                        let end = if custom && format.record_separator == "\0" {
                            "\0"
                        } else {
                            "\n"
                        };
                        if !csv && !format.tuples && format.footer {
                            if pending_record {
                                out.write_all(format.record_separator.as_bytes())?;
                            }
                            write!(out, "({rows} row{}){end}", if rows == 1 { "" } else { "s" })?
                        } else if pending_record {
                            out.write_all(end.as_bytes())?;
                        }
                    } else if !hidden && !format.quiet {
                        writeln!(out, "{}", done.tag()?)?
                    }
                }
                Message::CopyInResponse(_) if sync_pending => {
                    copy.as_mut().unwrap().send(&mut self.socket)?;
                    sync_pending = false;
                }
                Message::CopyOutResponse(_) | Message::CopyDone
                    if copy.as_ref().is_some_and(|t| !t.input) => {}
                Message::CopyData(data) if copy.as_ref().is_some_and(|t| !t.input) => {
                    copy.as_mut().unwrap().receive(data.data())
                }
                Message::ErrorResponse(error) => {
                    if sync_pending {
                        buf.clear();
                        frontend::sync(&mut buf);
                        self.socket.write_all(&buf)?;
                        self.socket.flush()?;
                        sync_pending = false;
                    }
                    tag = None;
                    // Server details may contain the entire ALTER ROLE statement.
                    if request == Request::Password {
                        self.last_error = "Password change failed.".into();
                        writeln!(io::stderr(), "{}", self.last_error)?;
                        continue;
                    }
                    self.last_error.clear();
                    let mut fields = error.fields();
                    while let Some(field) = fields.next()? {
                        let key = match field.type_() {
                            b'C' => "SQLSTATE",
                            b'M' => "ERROR",
                            b'D' => "DETAIL",
                            b'H' => "HINT",
                            b'W' => "CONTEXT",
                            b'R' => "ROUTINE",
                            _ => continue,
                        };
                        if !self.last_error.is_empty() {
                            self.last_error.push('\n')
                        }
                        self.last_error.push_str(&format!(
                            "{key}: {}",
                            String::from_utf8_lossy(field.value_bytes()).escape_debug()
                        ));
                        if field.type_() == b'M' {
                            writeln!(
                                io::stderr(),
                                "ERROR: {}",
                                String::from_utf8_lossy(field.value_bytes()).escape_debug()
                            )?
                        }
                    }
                }
                Message::ParameterStatus(p) => check_setting(p.name()?, p.value()?)?,
                Message::ReadyForQuery(r) => {
                    self.status = match r.status() {
                        b'I' => TxStatus::Idle,
                        b'T' => TxStatus::InTx,
                        b'E' => TxStatus::FailedTx,
                        _ => return Err("unknown transaction state".into()),
                    };
                    out.flush()?;
                    if copy.is_some()
                        && (sync_pending || tag.is_some() && self.status != TxStatus::InTx)
                    {
                        return Err("unexpected COPY completion".into());
                    }
                    if describe && tag.is_some() {
                        if !matches!(self.status, TxStatus::InTx) {
                            return Err("unexpected transaction state after Describe".into());
                        }
                        if values.is_empty() {
                            writeln!(out, "The command has no result columns.")?;
                        } else {
                            drop(out);
                            let query = format!(
                                r#"SELECT name AS "Column", pg_catalog.format_type(oid, modifier) AS "Type" FROM (VALUES {}) AS f(pos,name,oid,modifier) ORDER BY pos"#,
                                values.join(",")
                            );
                            return self.execute(&query, &names, format, Request::Execute);
                        }
                    }
                    return Ok(tag);
                }
                Message::ParseComplete if matches!(request, Request::Prepare(_)) => {
                    tag = Some(String::new())
                }
                Message::CloseComplete if matches!(request, Request::Close(_)) => {
                    tag = Some(String::new())
                }
                Message::ParseComplete
                | Message::BindComplete
                | Message::NoData
                | Message::NoticeResponse(_)
                | Message::NotificationResponse(_) => (),
                _ => return Err("unexpected server response".into()),
            }
        }
    }
}
