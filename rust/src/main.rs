mod bind;
mod catalog;
mod files;
mod local;
mod options;
mod pgpass;
mod scan;
mod script;
mod service;
mod variables;
mod wire;
use scan::Scanner;
mod db;
use rustyline::{DefaultEditor, error::ReadlineError};
use std::{
    fs::File,
    io::{self, IsTerminal, Read, Write},
    os::fd::AsFd,
};
fn connect_command(line: &str) -> Option<&str> {
    let line = line.trim();
    let cmd = line.split_whitespace().next()?;
    matches!(cmd, "\\c" | "\\connect").then(|| line[cmd.len()..].trim())
}

fn read(editor: &mut DefaultEditor, prompt: &str) -> Result<Option<String>, ReadlineError> {
    if io::stdin().is_terminal() {
        return match editor.readline(prompt) {
            Ok(line) => {
                if prompt.ends_with("> ") && connect_command(&line).is_none() {
                    editor.add_history_entry(line.as_str())?;
                }
                Ok(Some(line))
            }
            Err(ReadlineError::Eof) => Ok(None),
            Err(e) => Err(e),
        };
    }
    print!("{prompt}");
    io::stdout().flush()?;
    let mut line = String::new();
    io::stdin().read_line(&mut line)?;
    Ok((!line.is_empty()).then(|| line.strip_suffix('\n').unwrap_or(&line).to_owned()))
}
const TRANSACTION_LIMITS: &str = "SELECT pg_catalog.set_config(name,
       least(nullif(setting::int, 0), cap_ms)::text, true) AS effective_timeout,
       name
FROM pg_catalog.pg_settings
JOIN (VALUES ('lock_timeout', 5000),
             ('statement_timeout', 60000),
             ('idle_in_transaction_session_timeout', 300000)) AS limits(name, cap_ms)
USING (name)";

fn main() {
    if let Err(e) = run() {
        eprintln!("{}", e);
        std::process::exit(1)
    }
}
fn run() -> Result<(), Box<dyn std::error::Error>> {
    let Some(options::Invocation {
        mut settings,
        output,
        commands,
        mut vars,
    }) = options::parse()?
    else {
        return Ok(());
    };
    let mut editor = DefaultEditor::new()?;
    let quiet = output.quiet;
    let mut db = db::Connection::open(settings.resolve(None)?, output)?;
    let command_mode = !commands.is_empty();
    let mut commands = commands.into_iter();
    let interactive = !command_mode && io::stdin().is_terminal();
    if !quiet && !command_mode {
        println!("Use BEGIN; to start, end SQL statements with ; and quit with \\q.");
    }
    let mut scanner = Scanner::default();
    let mut pending = String::new();
    let mut bindings = bind::Bindings::default();
    let mut scripts = script::Scripts::default();
    if !command_mode && !interactive {
        let stdin = File::from(io::stdin().as_fd().try_clone_to_owned()?);
        scripts.scripted = stdin.metadata()?.is_file();
    }
    let mut had_failure = false;
    loop {
        let in_file = scripts.in_file();
        if std::mem::take(&mut db.failed) {
            if in_file {
                return Err("included script failed".into());
            }
            had_failure = true;
        }
        let interactive = interactive && !in_file;
        let state = db.state();
        let line = if in_file {
            let Some(line) = scripts.read()? else {
                if !pending.is_empty() || bindings.pending.is_some() {
                    return Err("incomplete included script".into());
                }
                continue;
            };
            line
        } else if command_mode {
            let Some(sql) = commands.next() else { break };
            sql
        } else {
            let prompt = if quiet && !io::stdin().is_terminal() {
                String::new()
            } else if pending.is_empty() && bindings.pending.is_none() {
                format!("{} [{}]> ", db.label, state)
            } else {
                "... ".into()
            };
            match read(&mut editor, &prompt) {
                Ok(Some(line)) => line,
                Ok(None) => break,
                Err(ReadlineError::Interrupted) => {
                    bindings.pending = None;
                    pending.clear();
                    scanner = Scanner::default();
                    continue;
                }
                Err(err) => return Err(err.into()),
            }
        };
        if line.contains('\0') {
            return Err("invalid SQL input".into());
        }
        let command = line.trim();
        let meta = !command_mode && !scanner.open() && command.starts_with('\\');
        if !scripts.active() {
            if scripts.skipped.open() || !meta {
                scripts.skipped.feed(&format!("{line}\n"));
                continue;
            }
            scripts.skipped = Scanner::default();
        }
        if meta {
            let cmd = command.split_whitespace().next().unwrap();
            let arg = command[cmd.len()..].trim();
            if !scripts.key.is_empty() {
                if cmd == r"\unrestrict" && arg == scripts.key {
                    scripts.key.clear()
                } else {
                    db.failed = true;
                    eprintln!("Refused. Restricted mode.");
                }
                continue;
            }
            if scripts.control(
                cmd,
                arg,
                &vars,
                !pending.is_empty() || bindings.pending.is_some(),
            )? || !scripts.active()
            {
                continue;
            }
            if in_file && matches!(cmd, r"\c" | r"\connect" | r"\prompt" | r"\quit" | r"\q") {
                return Err("command unavailable in included scripts".into());
            }
        }
        if let Some(bound) = bindings.pending.take() {
            if !interactive && command.split_whitespace().next() == Some(r"\gset") {
                return Err("gset cannot execute a binding".into());
            }
            match command {
                r"\g" | r"\gx" => {
                    bindings.run(&mut db, bound, command == r"\gx")?;
                    continue;
                }
                r"\r" | r"\reset" => (),
                _ if connect_command(command).is_some() => (),
                _ => {
                    db.failed = true;
                    eprintln!(r"Refused. Expected \g or \gx after binding.");
                    continue;
                }
            }
        }
        if meta
            && matches!(
                command.split_whitespace().next(),
                Some(r"\bind" | r"\parse" | r"\bind_named" | r"\close_prepared")
            )
        {
            bindings.command(
                &mut db,
                command,
                std::mem::take(&mut pending),
                std::mem::take(&mut scanner),
            )?;
            continue;
        }
        if meta {
            let cmd = command.split_whitespace().next().unwrap();
            let arg = command[cmd.len()..].trim();
            match cmd {
                r"\set" | r"\unset" | r"\prompt" => {
                    if let Err(e) =
                        variables::command(&mut vars, cmd, arg, interactive, &mut editor)
                    {
                        if !interactive {
                            return Err(e.into());
                        }
                        eprintln!("Refused. {e}");
                    }
                    continue;
                }
                r"\o" | r"\out" | r"\w" | r"\write" => {
                    if let Err(e) = db.output.file_command(cmd, arg, &pending) {
                        db.failed = true;
                        eprintln!("Refused. {e}")
                    }
                    continue;
                }
                r"\copy" => {
                    if state != "TX" {
                        db.failed = true;
                        eprintln!("Refused. COPY requires an active transaction.");
                        continue;
                    }
                    match files::Transfer::parse(arg) {
                        Ok(mut transfer) => db.copy(&mut transfer)?,
                        Err(e) => {
                            db.failed = true;
                            eprintln!("Refused. {e}")
                        }
                    }
                    continue;
                }
                _ => (),
            }
        }
        let catalog = if meta { catalog::query(command) } else { None };
        if meta
            && catalog.is_none()
            && command.split_whitespace().next() != Some(r"\gset")
            && !matches!(command, "\\g" | "\\gx" | "\\gdesc")
        {
            if let Some(target) = connect_command(command) {
                let problem = if state != "LOCKED" || !pending.is_empty() {
                    "Switching requires LOCKED and an empty query buffer."
                } else if target.is_empty()
                    || target == "-"
                    || target.contains(['`', '|', '\r', '\n'])
                {
                    "Specify a database name or connection string."
                } else {
                    let replacement =
                        options::is_dsn(target).then(|| options::Settings::from_dsn(target));
                    let config = match &replacement {
                        Some(new) => new.resolve(None),
                        None => settings.resolve(Some(target)),
                    };
                    if let Ok(config) = config
                        && db.switch(config).is_ok()
                    {
                        bindings = bind::Bindings::default();
                        if let Some(new) = replacement {
                            settings = new
                        }
                        if !quiet {
                            println!("{} [LOCKED]", db.label)
                        }
                        continue;
                    }
                    "Could not connect to the requested database."
                };
                if !interactive {
                    return Err(problem.into());
                }
                eprintln!("{problem} Connection unchanged.");
                continue;
            }
            match command {
                "\\q" | "\\quit" => break,
                "\\r" | "\\reset" => {
                    pending.clear();
                    scanner = Scanner::default();
                }
                "\\p" | "\\print" => {
                    if pending.is_empty() {
                        println!("Query buffer is empty.")
                    } else {
                        for part in pending.lines() {
                            println!("{}", part.escape_debug())
                        }
                    }
                }
                "\\?" => println!(
                    r"\?  Show commands
\copy table TO STDOUT  Export rows in a transaction
\copy table TO file | FROM file  Transfer local files, optionally with CSV HEADER
\o or \out [file]  Redirect query results or restore stdout
\w or \write file  Save unfinished SQL
\i or \include file  Run a file from the working directory
\ir or \include_relative file  Resolve relative to the including file
\if boolean | \elif boolean | \else | \endif  Select a branch
\restrict key | \unrestrict key  Disable or restore backslash commands
\set name [value] | \unset name  Set or remove a user variable
\prompt [message] name  Read a variable interactively
\gset [prefix]  Store one result row in variables
\g  Execute the query buffer
\gx  Execute the query buffer with expanded output once
\bind [value ...]  Bind text values to the current query, then use \g or \gx
\parse name  Prepare the current query without running it
\bind_named name [value ...]  Bind a prepared statement, then use \g or \gx
\close_prepared name  Close a prepared statement
\gdesc  Describe result columns without executing the query
Append S for system objects, + for details, x for one expanded result
\d [pattern]  List relations or describe matches
\dt \di \dv \dm \ds \dE  Tables, indexes, views, materialized views, sequences, foreign tables
\dn \du \l (\list) \df \dx  Schemas, roles, databases, functions, extensions
\dp (\z)  Privileges
\db \dg \drg \drds \ddp \dconfig \dd  Tablespaces, roles, settings and comments
\sv \sf  View and routine definitions
\df[a|n|p|t|w] \da  Filter routines or list aggregates
\dT \dD \do \dC \dc \dO \dL  Types, domains, operators, casts, conversions, collations, languages
\dP[itn] \dX  Partitioned relations and extended statistics
\dy \dRp \dRs  Event triggers, publications and subscriptions
\des \det \deu \dew  Foreign servers, tables, user mappings and wrappers
\dF \dFd \dFp \dFt  Text search configurations, dictionaries, parsers and templates
\dA \dAc \dAf \dAo \dAp  Access methods, classes, families, operators and support functions
\dl (\lo_list)  Large objects
\h (\help) [topic]  SQL syntax     \copyright  PostgreSQL license
\a \t \f \C \pset  Output format, tuples, separator, title and settings
\echo \qecho \warn  Print messages
\c or \connect database  Switch while LOCKED with an empty buffer
\conninfo  Show the connection
\p or \print  Show unfinished SQL
\r or \reset  Clear unfinished SQL
\x [on|off]  Toggle expanded output
\timing [on|off]  Toggle query timing
\errverbose  Show the last server error
\q or \quit  Disconnect"
                ),
                "\\conninfo" => println!("{}", db.label),
                "\\errverbose" => db.show_error(),
                _ => {
                    let args: Vec<_> = command.split_whitespace().collect();
                    if db.output.local(args[0], command[args[0].len()..].trim()) {
                        continue;
                    }
                    match args.as_slice() {
                        ["\\x" | "\\timing"] | ["\\x" | "\\timing", "on" | "off"] => {
                            let (setting, name) = if args[0] == "\\x" {
                                (&mut db.output.expanded, "Expanded display")
                            } else {
                                (&mut db.output.timing, "Timing")
                            };
                            *setting = args.get(1).map_or(!*setting, |arg| *arg == "on");
                            if !quiet {
                                println!("{name} is {}.", if *setting { "on" } else { "off" })
                            }
                        }
                        _ => {
                            db.failed = true;
                            eprintln!(
                                "Refused. Unsupported command or arguments. Use \\? for help."
                            )
                        }
                    }
                }
            }
            continue;
        }
        let mut prefix = None;
        let mut describe = false;
        let mut expanded = catalog.as_ref().is_some_and(|request| request.expanded);
        let (sql, params, current) = if let Some(catalog::Request { sql, params, .. }) = catalog {
            // Leave unfinished input alone and use the normal SQL guard below.
            let mut current = Scanner::default();
            current.feed(&sql);
            (sql, params, current)
        } else {
            let mut input = line;
            input.push('\n');
            let before = scanner.clone();
            let mut refs = Vec::new();
            let (mut complete, end) = scanner.scan_line(&input, !command_mode, &mut refs);
            if end < input.len() && !scripts.key.is_empty() {
                db.failed = true;
                eprintln!("Refused. Restricted mode.");
                pending.clear();
                scanner = Scanner::default();
                continue;
            }
            if refs.is_empty() {
                pending.push_str(&input[..end]);
            } else {
                // Only the original input can supply a backslash command.
                match variables::expand(&input[..end], &refs, &vars) {
                    Ok(part) => {
                        scanner = before;
                        complete = scanner.feed(&part) || end < input.len();
                        pending.push_str(&part);
                    }
                    Err(e) => {
                        if !interactive {
                            return Err(e.into());
                        }
                        eprintln!("Refused. {e}");
                        pending.clear();
                        scanner = Scanner::default();
                        continue;
                    }
                }
            }
            if end < input.len() {
                match input[end..].trim() {
                    suffix if !interactive && connect_command(suffix).is_some() => {
                        return Err("Refused. Database switches must be on a separate line.".into());
                    }
                    suffix if suffix.split_whitespace().next() == Some(r"\gset") => {
                        prefix = Some(suffix[r"\gset".len()..].trim().to_owned())
                    }
                    "\\g" => (),
                    "\\gx" => expanded = true,
                    "\\gdesc" => describe = true,
                    _ => {
                        db.failed = true;
                        eprintln!("Refused. Unsupported command or arguments. Use \\? for help.");
                        pending.clear();
                        scanner = Scanner::default();
                        continue;
                    }
                }
                if prefix.is_none() && scanner.empty() {
                    db.failed = true;
                    eprintln!("Query buffer is empty.");
                    pending.clear();
                    scanner = Scanner::default();
                    continue;
                }
            }
            if command_mode && (scanner.open() || scanner.empty()) {
                return Err("empty or incomplete SQL command".into());
            }
            if !command_mode && !complete {
                if scanner.empty() {
                    pending.clear()
                }
                continue;
            }
            let sql = std::mem::take(&mut pending);
            let current = std::mem::take(&mut scanner);
            (sql, vec![], current)
        };
        if let Some(prefix) = prefix {
            let result =
                if state != "TX" || !current.bindable() || !variables::valid_prefix(&prefix) {
                    Err("gset requires a query in a transaction and an optional prefix")
                } else {
                    db.capture(&sql)?
                        .ok_or("gset query failed")
                        .and_then(|row| row.apply(&mut vars, &prefix))
                };
            if let Err(e) = result {
                if !interactive {
                    return Err(e.into());
                }
                eprintln!("Refused. {e}");
            }
            continue;
        }
        match (state, current.command()) {
            ("LOCKED", "BEGIN") if !describe => {
                db.execute("BEGIN", &[])?;
                if db.state() == "TX" {
                    db.execute(TRANSACTION_LIMITS, &[])?;
                }
            }
            ("LOCKED", _) => {
                db.failed = true;
                eprintln!("Refused. Use BEGIN; first.")
            }
            (_, "ROLLBACK") if !describe => db.execute("ROLLBACK", &[])?,
            ("FAILED", _) => {
                db.failed = true;
                eprintln!("Refused. Use ROLLBACK; first.")
            }
            ("TX", "COMMIT") if !describe => {
                if in_file || scripts.scripted && !interactive {
                    db.failed = true;
                    eprintln!("Refused. Cannot confirm a script commit.");
                    continue;
                }
                db.review()?;
                let mut bytes = [0u8; 4];
                File::open("/dev/urandom")?.read_exact(&mut bytes)?;
                let code = format!("{:08x}", u32::from_be_bytes(bytes));
                // Let the editor display the input prompt after entering raw mode.
                let prompt = if io::stdin().is_terminal() {
                    writeln!(io::stderr(), "Commit code: {code}")?;
                    "Type the code to commit: "
                } else {
                    write!(io::stderr(), "Type {code} to commit: ")?;
                    ""
                };
                let answer = match read(&mut editor, prompt) {
                    Err(ReadlineError::Interrupted) => None,
                    other => other?,
                };
                if answer.as_deref().map(str::trim) == Some(&code) {
                    db.execute("COMMIT", &[])?
                } else {
                    db.failed = true;
                    if !io::stdin().is_terminal() {
                        let reply = answer.as_deref().unwrap_or_default();
                        let (_, end) = Scanner::default().scan_line(reply, true, &mut Vec::new());
                        if connect_command(&reply[end..]).is_some() {
                            return Err(
                                "Commit cancelled. Database switch read as confirmation.".into()
                            );
                        }
                    }
                    eprintln!("Commit cancelled.")
                }
            }
            ("TX", _) if describe && current.allowed() => db.describe(&sql)?,
            ("TX", _) if current.allowed() => {
                let previous = db.output.expanded;
                db.output.expanded |= expanded;
                db.execute(&sql, &params)?;
                db.output.expanded = previous;
            }
            _ => {
                db.failed = true;
                eprintln!("Refused. Unsupported statement.")
            }
        }
    }
    scripts.finish()?;
    if !interactive && db.state() != "LOCKED" {
        return Err("uncommitted transaction at end of input, disconnecting".into());
    }
    if !interactive && (had_failure || !scanner.empty()) {
        return Err("input failed or incomplete".into());
    }
    Ok(())
}
