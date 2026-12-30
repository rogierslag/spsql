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
        "\\dg" => include_str!("../../go/catalog/roles.sql"),
        "\\db" => include_str!("../../go/catalog/tablespaces.sql"),
        "\\drg" => include_str!("../../go/catalog/memberships.sql"),
        "\\drds" => include_str!("../../go/catalog/role_settings.sql"),
        "\\ddp" => include_str!("../../go/catalog/default_privileges.sql"),
        "\\dconfig" => include_str!("../../go/catalog/settings.sql"),
        "\\dC" => include_str!("../../go/catalog/casts.sql"),
        "\\dL" => include_str!("../../go/catalog/languages.sql"),
        "\\dA" => include_str!("../../go/catalog/methods.sql"),
        "\\dAc" => include_str!("../../go/catalog/classes.sql"),
        "\\dAf" => include_str!("../../go/catalog/families.sql"),
        "\\dAo" => include_str!("../../go/catalog/family_operators.sql"),
        "\\dAp" => include_str!("../../go/catalog/family_functions.sql"),
        "\\dl" | "\\lo_list" => include_str!("../../go/catalog/large_objects.sql"),
        "\\dy" => include_str!("../../go/catalog/event_triggers.sql"),
        "\\dRp" => include_str!("../../go/catalog/publications.sql"),
        "\\dRs" => include_str!("../../go/catalog/subscriptions.sql"),
        "\\des" => include_str!("../../go/catalog/servers.sql"),
        "\\deu" => include_str!("../../go/catalog/mappings.sql"),
        "\\dew" => include_str!("../../go/catalog/wrappers.sql"),
        "\\dn" => include_str!("../../go/catalog/schemas.sql"),
        "\\l" | "\\list" if !system => include_str!("../../go/catalog/databases.sql"),
        "\\dx" if !system => include_str!("../../go/catalog/extensions.sql"),
        _ => {
            args.push(schema.clone());
            match command {
                "\\df" | "\\da" | "\\dfa" | "\\dfn" | "\\dfp" | "\\dft" | "\\dfw" => {
                    args.push(command.strip_prefix("\\df").unwrap_or("a").into());
                    include_str!("../../go/catalog/functions.sql")
                }
                cmd if cmd.starts_with("\\dP") => {
                    let filters = &cmd[3..];
                    if filters
                        .chars()
                        .any(|c| !"itn".contains(c) || filters.matches(c).count() > 1)
                    {
                        return None;
                    }
                    args.push(filters.into());
                    include_str!("../../go/catalog/partitions.sql")
                }
                "\\sv" => include_str!("../../go/catalog/views.sql"),
                "\\sf" => include_str!("../../go/catalog/routines.sql"),
                "\\dT" => include_str!("../../go/catalog/types.sql"),
                "\\dD" => include_str!("../../go/catalog/domains.sql"),
                "\\do" => include_str!("../../go/catalog/operators.sql"),
                "\\dc" => include_str!("../../go/catalog/conversions.sql"),
                "\\dO" => include_str!("../../go/catalog/collations.sql"),
                "\\dd" => include_str!("../../go/catalog/comments.sql"),
                "\\det" => include_str!("../../go/catalog/foreign_tables.sql"),
                "\\dF" => include_str!("../../go/catalog/pg_ts_config.sql"),
                "\\dFd" => include_str!("../../go/catalog/pg_ts_dict.sql"),
                "\\dFp" => include_str!("../../go/catalog/pg_ts_parser.sql"),
                "\\dFt" => include_str!("../../go/catalog/pg_ts_template.sql"),
                "\\dX" => include_str!("../../go/catalog/statistics.sql"),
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
