use crate::{
    db::{Connection, PreparedStatus},
    scan::Scanner,
    wire::Request,
};
use std::collections::HashMap;

#[derive(Default)]
pub struct Bindings {
    prepared: HashMap<String, String>,
    pub pending: Option<Binding>,
}

pub struct Binding {
    name: Option<String>,
    sql: String,
    params: Vec<String>,
}

// Values are text. A doubled quote inside a quoted argument is one quote.
pub fn arguments(mut input: &str) -> Option<Vec<String>> {
    if input.contains('`') {
        return None;
    }
    let mut args = Vec::new();
    while !input.is_empty() {
        let mut value = String::new();
        if let Some(rest) = input.strip_prefix('\'') {
            input = rest;
            loop {
                let (before, after) = input.split_once('\'')?;
                value.push_str(before);
                input = after;
                let Some(rest) = input.strip_prefix('\'') else {
                    break;
                };
                value.push('\'');
                input = rest;
            }
        } else {
            let end = input.find(char::is_whitespace).unwrap_or(input.len());
            if input[..end].contains('\'') {
                return None;
            }
            value.push_str(&input[..end]);
            input = &input[end..];
        }
        if !input.is_empty() && !input.starts_with(char::is_whitespace) {
            return None;
        }
        args.push(value);
        input = input.trim_start();
    }
    Some(args)
}

impl Bindings {
    pub fn command(
        &mut self,
        db: &mut Connection,
        line: &str,
        sql: String,
        scanner: Scanner,
    ) -> Result<(), String> {
        let cmd = line.split_whitespace().next().unwrap();
        if db.state() == "TX"
            && let Some(mut args) = arguments(line[cmd.len()..].trim())
        {
            let name = if cmd != r"\bind" && !args.is_empty() {
                args.remove(0)
            } else {
                String::new()
            };
            match cmd {
                r"\bind" if scanner.bindable() && args.len() <= 65535 => {
                    self.pending = Some(Binding {
                        name: None,
                        sql,
                        params: args,
                    });
                    return Ok(());
                }
                r"\parse" if scanner.preparable() && !name.is_empty() && args.is_empty() => {
                    db.request(&sql, &[], Request::Prepare(&name))?;
                    if db.state() == "TX" {
                        self.prepared.insert(name, sql);
                    }
                    return Ok(());
                }
                r"\bind_named" if sql.is_empty() && args.len() <= 65535 => {
                    if let Some(original) = self.prepared.get(&name) {
                        self.pending = Some(Binding {
                            name: Some(name),
                            sql: original.clone(),
                            params: args,
                        });
                        return Ok(());
                    }
                }
                r"\close_prepared" if sql.is_empty() && args.is_empty() => {
                    if let Some(original) = self.prepared.get(&name) {
                        match db.verify_prepared(&name, original)? {
                            PreparedStatus::VerificationFailed => return Ok(()),
                            PreparedStatus::Stale => {
                                self.prepared.remove(&name);
                            }
                            PreparedStatus::Valid => {
                                db.request("", &[], Request::Close(&name))?;
                                if db.state() == "TX" {
                                    self.prepared.remove(&name);
                                }
                                return Ok(());
                            }
                        }
                    }
                }
                _ => (),
            }
        }
        db.failed = true;
        eprintln!(
            "Refused. Check the transaction, query buffer, prepared statement and arguments."
        );
        Ok(())
    }

    pub fn run(&mut self, db: &mut Connection, b: Binding, expanded: bool) -> Result<(), String> {
        if db.state() != "TX" {
            db.failed = true;
            eprintln!("Refused. Binding requires an active transaction.");
            return Ok(());
        }
        let request = if let Some(name) = &b.name {
            match db.verify_prepared(name, &b.sql)? {
                PreparedStatus::VerificationFailed => return Ok(()),
                PreparedStatus::Stale => {
                    self.prepared.remove(name);
                    db.failed = true;
                    eprintln!("Refused. Stale prepared statement.");
                    return Ok(());
                }
                PreparedStatus::Valid => Request::Named(name),
            }
        } else {
            Request::Execute
        };
        let previous = db.output.expanded;
        db.output.expanded |= expanded;
        db.request(&b.sql, &b.params, request)?;
        db.output.expanded = previous;
        Ok(())
    }
}
