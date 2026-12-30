// Both clients embed the same queries. Lines starting with --+ add verbose columns.
pub fn query(line: &str) -> Option<(String, Vec<String>)> {
    let command = line.split_whitespace().next()?;
    let arg = line[command.len()..].trim();
    let verbose = command.ends_with('+');
    let command = command.strip_suffix('+').unwrap_or(command);
    let system = command.ends_with('S');
    let command = command.strip_suffix('S').unwrap_or(command);
    let (mut name, schema) = pattern(arg)?;
    if system && arg.is_empty() {
        name = "%".into()
    }
    let mut args = vec![name];
    let sql = match command {
        "\\du" => include_str!("../../go/catalog/roles.sql"),
        "\\dn" => include_str!("../../go/catalog/schemas.sql"),
        "\\l" | "\\list" if !system => include_str!("../../go/catalog/databases.sql"),
        "\\dx" if !system => include_str!("../../go/catalog/extensions.sql"),
        _ => {
            args.push(schema.clone());
            match command {
                "\\df" => include_str!("../../go/catalog/functions.sql"),
                "\\dp" | "\\z" if !verbose => include_str!("../../go/catalog/privileges.sql"),
                "\\d" if !arg.is_empty() => include_str!("../../go/catalog/describe.sql"),
                _ => {
                    let mut kinds = String::new();
                    for c in command.strip_prefix("\\d")?.chars() {
                        kinds.push_str(match c {
                            't' => "rp",
                            'v' => "v",
                            'm' => "m",
                            's' => "S",
                            'i' => "iI",
                            'E' => "f",
                            _ => return None,
                        })
                    }
                    if kinds.is_empty() {
                        kinds = "rpvmSf".into()
                    }
                    args.push(kinds);
                    include_str!("../../go/catalog/relations.sql")
                }
            }
        }
    };
    if args.len() == 1 && !schema.is_empty() {
        return None;
    }
    Some((
        if verbose {
            sql.replace("--+", "")
        } else {
            sql.to_owned()
        },
        args,
    ))
}

// Convert psql globs to LIKE parameters. Empty strings mean no filter.
fn pattern(arg: &str) -> Option<(String, String)> {
    let mut part = String::new();
    let mut schema = String::new();
    let mut quoted = false;
    let mut chars = arg.chars().peekable();
    while let Some(mut c) = chars.next() {
        if c == '"' {
            if !quoted || chars.next_if_eq(&'"').is_none() {
                quoted = !quoted;
                continue;
            }
        } else if !quoted {
            match c {
                '.' if schema.is_empty() && !part.is_empty() => {
                    schema = std::mem::take(&mut part);
                    continue;
                }
                '*' => {
                    part.push('%');
                    continue;
                }
                '?' => {
                    part.push('_');
                    continue;
                }
                '_' | '$' | '%' => (),
                _ if c.is_ascii_alphanumeric() || !c.is_ascii() => c = c.to_ascii_lowercase(),
                _ => return None,
            }
        }
        if matches!(c, '_' | '%' | '\\') {
            part.push('\\')
        }
        part.push(c)
    }
    (!quoted && (arg.is_empty() || !part.is_empty())).then_some((part, schema))
}
