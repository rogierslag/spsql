use crate::options::Output;
use std::io::{self, IsTerminal};

pub fn escape_controls(text: &str) -> String {
    text.chars().fold(String::new(), |mut s, c| {
        if c.is_control() {
            s.extend(c.escape_debug())
        } else {
            s.push(c)
        }
        s
    })
}

pub fn refusal(line: &str) -> &'static str {
    match line.split_whitespace().next().unwrap() {
        r"\;" => r"Send one statement at a time.",
        r"\watch" => r"\watch requires LOCKED.",
        r"\gexec" => r"Automatic execution is disabled. Use \g with a new query.",
        r"\!" | r"\getenv" | r"\setenv" => r"Shell and environment commands are disabled.",
        r"\cd" => r"The working directory is fixed. Use an explicit path.",
        r"\startpipeline" | r"\sendpipeline" | r"\syncpipeline" | r"\endpipeline"
        | r"\flushrequest" | r"\flush" | r"\getresults" => {
            r"Pipelines are disabled. Wait for each statement to finish."
        }
        r"\encoding" => "Only UTF8 is supported.",
        r"\s" => r"History stays in memory. Use \w to save the current query.",
        _ => r"Unsupported command or arguments. Use \? for help.",
    }
}

fn toggle(setting: &mut bool, value: &str) -> bool {
    *setting = match value {
        "" => !*setting,
        "on" => true,
        "off" => false,
        _ => return false,
    };
    true
}

impl Output {
    fn format(&mut self, unaligned: bool) {
        self.csv = false;
        self.unaligned = unaligned;
        self.raw = unaligned && !io::stdout().is_terminal();
        if !self.custom_separator {
            self.separator = if unaligned { "|" } else { "\t" }.into()
        }
    }
    pub fn null_text(&self) -> &str {
        self.null
            .as_deref()
            .unwrap_or(if self.unaligned { "" } else { "<NULL>" })
    }
    pub fn local(&mut self, command: &str, arg: &str) -> bool {
        if arg.contains('`') || arg.chars().any(char::is_control) {
            return false;
        }
        match command {
            r"\encoding" if arg.is_empty() => println!("UTF8"),
            r"\encoding" if arg.eq_ignore_ascii_case("UTF8") => (),
            "\\copyright" if arg.is_empty() => {
                print!("{}", include_str!("../../go/postgres-copyright.txt"))
            }
            "\\h" | "\\help" => {
                let topic = arg.strip_suffix(';').unwrap_or(arg).to_ascii_uppercase();
                let mut found = false;
                for line in include_str!("../../go/help.txt").lines() {
                    if topic == "*" || line.starts_with(&topic) {
                        println!("{line}");
                        found = true
                    }
                }
                return found;
            }
            "\\echo" | "\\qecho" | "\\warn" => {
                let message = match arg {
                    "-n" => String::new(),
                    _ => arg
                        .strip_prefix("-n ")
                        .map_or_else(|| format!("{arg}\n"), str::to_owned),
                };
                if command == "\\warn" {
                    eprint!("{message}")
                } else if command == r"\qecho" {
                    if self.writer().write_all(message.as_bytes()).is_err() {
                        return false;
                    }
                } else {
                    print!("{message}")
                }
            }
            "\\a" if arg.is_empty() => self.format(!self.unaligned),
            "\\t" => return toggle(&mut self.tuples, arg),
            "\\C" => self.title = arg.into(),
            "\\f" => {
                self.separator = arg.into();
                self.custom_separator = true
            }
            "\\pset" => {
                let (key, value) = arg.split_once(' ').unwrap_or((arg, ""));
                let value = value.trim();
                match key {
                    "" => println!(
                        "format {}\ntuples_only {}\nexpanded {}\nfieldsep {}\ntitle {}\nnull {}\nfooter {}",
                        if self.csv {
                            "csv"
                        } else if self.unaligned {
                            "unaligned"
                        } else {
                            "aligned"
                        },
                        self.tuples,
                        self.expanded,
                        self.separator.escape_debug(),
                        self.title,
                        self.null_text(),
                        self.footer
                    ),
                    "format" if matches!(value, "aligned" | "unaligned") => {
                        self.format(value == "unaligned")
                    }
                    "tuples_only" => return toggle(&mut self.tuples, value),
                    "expanded" => return toggle(&mut self.expanded, value),
                    "footer" => return toggle(&mut self.footer, value),
                    "fieldsep" => {
                        self.separator = value.into();
                        self.custom_separator = true
                    }
                    "title" => self.title = value.into(),
                    "null" => self.null = Some(value.into()),
                    _ => return false,
                }
            }
            _ => return false,
        }
        true
    }
}
