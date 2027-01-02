use std::collections::{HashMap, HashSet};

pub type Variables = HashMap<String, String>;
const INVALID: &str = "invalid or reserved variable name or arguments";
const MISSING: &str = "expected a defined, quoted variable";

pub fn valid_prefix(name: &str) -> bool {
    name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
}
fn valid_name(name: &str) -> bool {
    !name.is_empty()
        && valid_prefix(name)
        && !include_str!("../../go/reserved.txt")
            .lines()
            .any(|setting| name.eq_ignore_ascii_case(setting))
}

pub fn assignments(args: Vec<String>) -> Result<(Variables, bool), String> {
    let mut stop_on_error = false;
    let mut vars = Variables::new();
    for arg in args {
        let (name, value) = arg
            .split_once('=')
            .map_or((arg.as_str(), None), |(n, v)| (n, Some(v)));
        if name == "ON_ERROR_STOP" {
            stop_on_error = value
                .map(crate::script::boolean)
                .transpose()
                .map_err(|e| format!("ON_ERROR_STOP: {e}"))?
                .unwrap_or(false);
            continue;
        }
        if !valid_name(name) {
            return Err(INVALID.into());
        }
        if let Some(value) = value {
            vars.insert(name.into(), value.into());
        } else {
            vars.remove(name);
        }
    }
    Ok((vars, stop_on_error))
}

pub fn command(
    vars: &mut Variables,
    cmd: &str,
    arg: &str,
    interactive: bool,
    editor: &mut crate::completion::Editor,
) -> Result<(), &'static str> {
    let args = crate::bind::arguments(arg).ok_or(INVALID)?;
    let (name, value) = match (cmd, args.as_slice()) {
        (r"\unset", [name]) => (name, None),
        (r"\set", [name]) => (name, Some(String::new())),
        (r"\set", [name, value]) => (name, Some(value.clone())),
        (r"\prompt", [name] | [_, name]) if valid_name(name) => {
            if !interactive {
                return Err("prompt requires interactive input");
            }
            let prompt = if args.len() == 1 {
                format!("{name}: ")
            } else {
                args[0].chars().filter(|c| !c.is_control()).collect()
            };
            let value = editor.readline(&prompt).map_err(|_| "prompt cancelled")?;
            if value.contains('\0') {
                return Err(INVALID);
            }
            (name, Some(value))
        }
        _ => return Err(INVALID),
    };
    if !valid_name(name) {
        return Err(INVALID);
    }
    if let Some(value) = value {
        vars.insert(name.clone(), value);
    } else {
        vars.remove(name);
    }
    Ok(())
}

pub fn expand(line: &str, refs: &[usize], vars: &Variables) -> Result<String, &'static str> {
    let mut out = String::new();
    let mut start = 0;
    for &i in refs {
        let q = line.as_bytes()[i + 1] as char;
        if !matches!(q, '\'' | '"') {
            return Err(MISSING);
        }
        let (name, _) = line[i + 2..].split_once(q).ok_or(MISSING)?;
        let value = vars.get(name).ok_or(MISSING)?;
        out.push_str(&line[start..i]);
        if q == '\'' {
            out.push_str(" E'");
            out.push_str(&value.replace('\\', "\\\\").replace('\'', "''"));
            out.push_str("' ");
        } else {
            out.push_str(" \"");
            out.push_str(&value.replace('"', "\"\""));
            out.push_str("\" ");
        }
        start = i + name.len() + 3;
    }
    out.push_str(&line[start..]);
    Ok(out)
}

#[derive(Default)]
pub struct Capture {
    pub names: Vec<String>,
    pub values: Vec<Option<String>>,
    pub rows: usize,
}
impl Capture {
    pub fn apply(self, vars: &mut Variables, prefix: &str) -> Result<(), &'static str> {
        if self.rows != 1 || self.names.len() != self.values.len() {
            return Err("gset requires exactly one row");
        }
        let names: Vec<_> = self
            .names
            .iter()
            .map(|name| format!("{prefix}{name}"))
            .collect();
        let mut seen = HashSet::new();
        if names
            .iter()
            .any(|name| !valid_name(name) || !seen.insert(name))
        {
            return Err(INVALID);
        }
        for (name, value) in names.into_iter().zip(self.values) {
            if let Some(value) = value {
                vars.insert(name, value);
            } else {
                vars.remove(&name);
            }
        }
        Ok(())
    }
}
