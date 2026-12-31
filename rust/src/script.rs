use crate::{files, scan::Scanner, variables::Variables};
use std::{
    fs::File,
    io::{BufRead, BufReader},
    os::unix::fs::MetadataExt,
    path::PathBuf,
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

struct Source {
    path: PathBuf,
    id: (u64, u64),
    reader: BufReader<File>,
    parent: Vec<Branch>,
}

#[derive(Default)]
struct Branch {
    eligible: bool,
    active: bool,
    taken: bool,
    otherwise: bool,
}

#[derive(Default)]
pub struct Scripts {
    files: Vec<Source>,
    branches: Vec<Branch>,
    pub key: String,
    pub scripted: bool,
    pub top_file: bool,
    pub skipped: Scanner,
}

fn condition(arg: &str, vars: &Variables) -> Result<bool> {
    let value = match arg.strip_prefix(':') {
        Some(name) => vars.get(name).map_or("", String::as_str),
        None => arg,
    };
    Ok(boolean(value)?)
}

pub fn boolean(value: &str) -> std::result::Result<bool, &'static str> {
    match value.to_ascii_lowercase().as_str() {
        "1" | "t" | "tr" | "tru" | "true" | "y" | "ye" | "yes" | "on" => Ok(true),
        "0" | "f" | "fa" | "fal" | "fals" | "false" | "n" | "no" | "of" | "off" => Ok(false),
        _ => Err("expected a Boolean condition"),
    }
}

impl Scripts {
    fn include(&mut self, arg: &str, relative: bool) -> Result<()> {
        if self.files.len() >= 32 {
            return Err("include nesting limit exceeded".into());
        }
        let mut path = files::local_path(arg)?.to_owned();
        if relative && let Some(parent) = self.files.last() {
            path = parent.path.with_file_name(path);
        }
        self.push(path)
    }
    pub fn push(&mut self, path: PathBuf) -> Result<()> {
        let file = files::open_input(&path)?;
        let info = file.metadata()?;
        let id = (info.dev(), info.ino());
        if self.files.iter().any(|f| f.id == id) {
            return Err("recursive include".into());
        }
        self.files.push(Source {
            path,
            id,
            reader: BufReader::new(file),
            parent: std::mem::take(&mut self.branches),
        });
        Ok(())
    }

    pub fn included(&self) -> bool {
        self.files.len() > usize::from(self.top_file)
    }
    pub fn in_file(&self) -> bool {
        !self.files.is_empty()
    }

    pub fn read(&mut self) -> Result<Option<String>> {
        let mut line = String::new();
        if self.files.last_mut().unwrap().reader.read_line(&mut line)? == 0 {
            self.finish()?;
            self.branches = self.files.pop().unwrap().parent;
            if self.files.is_empty() {
                self.top_file = false;
            }
            return Ok(None);
        }
        if line.ends_with('\n') {
            line.pop();
        }
        Ok(Some(line))
    }

    pub fn finish(&self) -> Result<()> {
        if !self.branches.is_empty() {
            return Err(r"missing \endif".into());
        }
        if !self.key.is_empty() {
            return Err(r"missing \unrestrict".into());
        }
        Ok(())
    }

    pub fn active(&self) -> bool {
        self.branches.last().is_none_or(|b| b.active)
    }

    pub fn control(&mut self, cmd: &str, arg: &str, vars: &Variables, busy: bool) -> Result<bool> {
        match cmd {
            r"\if" | r"\elif" | r"\else" | r"\endif" => (),
            r"\i" | r"\include" | r"\ir" | r"\include_relative" | r"\restrict" | r"\unrestrict" => {
                if !self.active() {
                    return Ok(true);
                }
            }
            _ => return Ok(false),
        }
        if busy {
            return Err("script command requires an empty query buffer".into());
        }
        self.scripted = true;
        match cmd {
            r"\i" | r"\include" | r"\ir" | r"\include_relative" => {
                self.include(arg, matches!(cmd, r"\ir" | r"\include_relative"))?;
                return Ok(true);
            }
            r"\restrict" => {
                if arg.is_empty() || !arg.bytes().all(|c| c.is_ascii_alphanumeric()) {
                    return Err("expected an alphanumeric restriction key".into());
                }
                self.key = arg.into();
                return Ok(true);
            }
            r"\unrestrict" => return Err("not restricted".into()),
            r"\if" => self.branches.push(Branch {
                eligible: self.active(),
                ..Branch::default()
            }),
            _ => (),
        }
        let b = self
            .branches
            .last_mut()
            .ok_or("unexpected conditional command")?;
        if matches!(cmd, r"\else" | r"\endif") && !arg.is_empty() {
            return Err("unexpected conditional argument".into());
        }
        if cmd == r"\endif" {
            self.branches.pop();
            return Ok(true);
        }
        if b.otherwise {
            return Err("unexpected branch after else".into());
        }
        b.otherwise = cmd == r"\else";
        // Only evaluate conditions that can still select a branch.
        b.active = b.eligible && !b.taken && (b.otherwise || condition(arg, vars)?);
        b.taken |= b.active;
        Ok(true)
    }
}
