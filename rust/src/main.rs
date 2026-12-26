mod db;
use rustyline::{DefaultEditor, error::ReadlineError};
use std::{
    env,
    fs::File,
    io::{self, IsTerminal, Read, Write},
};
fn read(editor: &mut DefaultEditor, prompt: &str) -> Result<Option<String>, ReadlineError> {
    if io::stdin().is_terminal() {
        return match editor.readline(prompt) {
            Ok(line) => {
                if prompt.ends_with("> ") {
                    editor.add_history_entry(line.as_str())?;
                }
                Ok(Some(line))
            }
            Err(ReadlineError::Interrupted) => Ok(Some("\\r".into())),
            Err(ReadlineError::Eof) => Ok(None),
            Err(e) => Err(e),
        };
    }
    print!("{prompt}");
    io::stdout().flush()?;
    let mut line = String::new();
    io::stdin().read_line(&mut line)?;
    Ok(line.strip_suffix('\n').map(str::to_owned))
}
fn allowed(sql: &str) -> bool {
    matches!(
        sql.split_whitespace()
            .next()
            .unwrap_or("")
            .to_ascii_uppercase()
            .as_str(),
        "SELECT"
            | "INSERT"
            | "UPDATE"
            | "DELETE"
            | "WITH"
            | "VALUES"
            | "TABLE"
            | "SHOW"
            | "EXPLAIN"
            | "MERGE"
            | "TRUNCATE"
            | "CREATE"
            | "ALTER"
            | "DROP"
    )
}
const TRANSACTION_LIMITS: &str = "SELECT pg_catalog.set_config(name,
       least(nullif(setting::int, 0), cap_ms)::text, true) AS effective_timeout,
       name
FROM pg_catalog.pg_settings
JOIN (VALUES ('lock_timeout', 5000),
             ('idle_in_transaction_session_timeout', 300000)) AS limits(name, cap_ms)
USING (name)";

fn main() {
    if let Err(e) = run() {
        eprintln!("{}", e);
        std::process::exit(1)
    }
}
fn run() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = env::args().skip(1).collect();
    if args.len() > 1 || args.first().is_some_and(|a| a.starts_with('-')) {
        println!("Usage: spsql-rust [postgresql://user@host/database] (or use PG* variables)");
        if args.len() == 1 && matches!(&args[0][..], "-h" | "--help") {
            return Ok(());
        }
        return Err("invalid arguments".into());
    }
    let mut editor = DefaultEditor::new()?;
    let mut db = db::Connection::open(&args.join(""))?;
    println!("Use BEGIN; to start, end SQL lines with ; and quit with \\q.");
    let mut pending = String::new();
    loop {
        let state = db.state();
        let prompt = if pending.is_empty() {
            format!("{} [{}]> ", db.label, state)
        } else {
            "... ".into()
        };
        let line = match read(&mut editor, &prompt)? {
            Some(l) => l,
            None => break,
        };
        match line.trim() {
            "\\q" => break,
            "\\r" => {
                pending.clear();
                continue;
            }
            "" if pending.is_empty() => continue,
            _ => (),
        }
        pending.push_str(&line);
        pending.push('\n');
        if !line.trim_end().ends_with(';') {
            continue;
        }
        let input = std::mem::take(&mut pending);
        let sql = input.trim();
        let command = sql.strip_suffix(';').unwrap().trim().to_ascii_uppercase();
        match (state, command.as_str()) {
            ("LOCKED", "BEGIN") => {
                db.execute("BEGIN")?;
                if db.state() == "TX" {
                    db.execute(TRANSACTION_LIMITS)?;
                }
            }
            ("LOCKED", _) => println!("Refused. Use BEGIN; first."),
            (_, "ROLLBACK") => db.execute("ROLLBACK")?,
            ("FAILED", _) => println!("Refused. Use ROLLBACK; first."),
            ("TX", "COMMIT") => {
                let mut bytes = [0u8; 4];
                File::open("/dev/urandom")?.read_exact(&mut bytes)?;
                let code = format!("{:08x}", u32::from_be_bytes(bytes));
                let answer = read(&mut editor, &format!("Type {} to commit: ", code))?;
                if answer.as_deref().map(str::trim) == Some(&code) {
                    db.execute("COMMIT")?
                } else {
                    println!("Commit cancelled.")
                }
            }
            ("TX", _) if allowed(sql) => db.execute(sql)?,
            _ => println!("Refused. Unsupported statement."),
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn statement_allowlist() {
        for sql in [
            "SELECT 1;",
            "update checks set i=2;",
            "WITH c AS (SELECT 1) SELECT * FROM c;",
        ] {
            assert!(allowed(sql), "{sql}");
        }
        for sql in [
            "COMMIT;",
            "END;",
            "ROLLBACK;",
            "/* */ END;",
            "PREPARE TRANSACTION 'tx';",
            "COPY checks FROM STDIN;",
        ] {
            assert!(!allowed(sql), "{sql}");
        }
    }
}
