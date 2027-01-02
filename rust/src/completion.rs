use crate::{
    db::Connection,
    scan::Scanner,
    wire::{Capture, Request},
};
use rustyline::{
    Context, Helper, completion::Completer, error::ReadlineError, highlight::Highlighter,
    hint::Hinter, validate::Validator,
};
use std::{cell::RefCell, collections::HashMap};

// The safety scanner only needs boundaries around words and quotes. Coalesce
// numeric literals, parameters and operators for grammar prediction.
static ATOM: std::sync::LazyLock<regex_lite::Regex> = std::sync::LazyLock::new(|| {
    regex_lite::Regex::new(include_str!("../../go/completion.regex").trim()).unwrap()
});

const WORDS: &str = include_str!("../../go/completion.txt");
const SQL: &str = include_str!("../../go/completion.sql");

#[derive(Default)]
struct Completion {
    prefix: String,
    words: Vec<String>,
    kind: &'static str,
    schema: String,
    table: String,
    column: String,
    join_schema: String,
    join_table: String,
    used: Vec<String>,
}

fn letter(t: &str) -> bool {
    t.as_bytes()
        .first()
        .is_some_and(|b| b.is_ascii_alphabetic() || *b == b'_' || *b >= 128)
}

fn identifier(t: &str) -> String {
    if let Some(name) = t.strip_prefix('"').and_then(|v| v.strip_suffix('"')) {
        name.replace("\"\"", "\"")
    } else if letter(t) {
        t.into()
    } else {
        String::new()
    }
}

#[derive(Default)]
struct Projection<'a> {
    name: &'a str,
    columns: Vec<&'a str>,
    schema: String,
    table: String,
}

// Track query scopes separately from expression parentheses. A closed
// subquery contributes its projected names, never its internal table aliases.
fn query_sources<'a>(
    t: &'a [String],
    h: &[&str],
    n: usize,
) -> (Vec<usize>, HashMap<String, Projection<'a>>) {
    let mut frames = Vec::new();
    let mut sources = Vec::new();
    let mut base = 0;
    let mut local = HashMap::new();
    for (i, word) in t.iter().enumerate() {
        if i == n {
            continue;
        }
        match word.as_str() {
            "(" => frames.push((i, base, sources.len())),
            ")" => {
                let Some((start, outer, size)) = frames.pop() else {
                    continue;
                };
                if i > n && start < n {
                    break;
                }
                sources.truncate(size);
                base = outer;
                if !frames.is_empty() || start < 1 || start + 1 >= i || t[start + 1] != "select" {
                    continue;
                }
                let name = if start >= 2 && t[start - 1] == "as" && h[start - 2] == "name" {
                    &t[start - 2]
                } else if matches!(t[start - 1].as_str(), "from" | "join") {
                    let mut j = i + 1;
                    if j < t.len() && t[j] == "as" {
                        j += 1
                    }
                    if j >= t.len() || h[j] != "name" {
                        continue;
                    }
                    sources.push(j);
                    &t[j]
                } else {
                    continue;
                };
                let mut p = Projection {
                    name,
                    ..Default::default()
                };
                let mut depth = 0;
                for j in start + 2..=i {
                    if depth == 0 && (j == i || matches!(t[j].as_str(), "," | "from")) {
                        if !h[j - 1].is_empty() && !identifier(&t[j - 1]).is_empty() {
                            p.columns.push(&t[j - 1]);
                        }
                        if t[j] == "," {
                            continue;
                        }
                        if t[j] == "from" && j == start + 3 && t[j - 1] == "*" && j + 1 < i {
                            p.table = identifier(&t[j + 1]);
                            if j + 3 < i && t[j + 2] == "." {
                                p.schema = p.table;
                                p.table = identifier(&t[j + 3])
                            }
                        }
                        break;
                    }
                    match t[j].as_str() {
                        "(" => depth += 1,
                        ")" => depth -= 1,
                        _ => (),
                    }
                }
                local.insert(identifier(name), p);
            }
            "select" | "union" | "except" | "intersect" if i < n => base = sources.len(),
            _ => (),
        }
        if matches!(h[i], "relation" | "object") {
            sources.push(i)
        }
    }
    (sources.split_off(base), local)
}

impl Completion {
    fn projected<'a>(&mut self, names: impl Iterator<Item = &'a str>) -> bool {
        let prefix = self.prefix.to_ascii_lowercase();
        let mut matches: Vec<_> = names
            .filter(|name| {
                (name.starts_with(&prefix) || name.starts_with(&self.prefix))
                    && !name.chars().any(char::is_control)
            })
            .map(str::to_owned)
            .collect();
        if matches.is_empty() || matches.len() > 100 {
            return false;
        }
        matches.sort();
        matches.dedup();
        self.words = matches;
        true
    }

    fn local(&mut self, groups: &[&str]) {
        let upper = self.prefix.to_ascii_uppercase();
        for line in WORDS.lines() {
            let mut words = line.split_whitespace();
            if words.next().is_some_and(|group| groups.contains(&group)) {
                self.words.extend(
                    words
                        .filter(|w| {
                            w.starts_with(&self.prefix)
                                || !w.starts_with('\\') && w.starts_with(&upper)
                        })
                        .map(str::to_owned),
                );
            }
        }
    }

    // The SQL scanner knows where quoted tokens and comments end, even across lines.
    fn at(pending: &str, left: &str, right: &str, state: &str, bound: bool) -> Self {
        let mut c = Self::default();
        if pending.len() + left.len() + right.len() > 65536 {
            return c;
        }
        let sql = format!("{pending}{left}");
        if sql.contains('\0') || right.contains('\0') {
            return c;
        }
        let mut scan = Scanner::default();
        let mut starts = Vec::new();
        let (_, end) = scan.scan_tokens(&sql, true, &mut Vec::new(), Some(&mut starts));
        if end < sql.len() {
            c.prefix = sql[end..].into();
            if end < pending.len() || c.prefix.contains([' ', '\t', '\n']) {
                return c;
            }
            if bound {
                c.local(&["BOUND"]);
                return c;
            }
            c.local(&["ALL", state]);
            if !pending.is_empty() {
                c.words
                    .retain(|w| !matches!(w.as_str(), r"\c" | r"\connect" | r"\password"));
            }
            if state != "FAILED" {
                c.local(&["READY"])
            }
            return c;
        }
        if bound {
            return c;
        }
        let mut tokens = Vec::new();
        starts.push(sql.len());
        let mut until = 0;
        for pair in starts.windows(2) {
            if pair[0] < until {
                continue;
            }
            if let Some(atom) = ATOM.find(&sql[pair[0]..]) {
                until = pair[0] + atom.end();
                tokens.push(
                    match atom.as_str().as_bytes()[0] {
                        b'$' => "PARAM",
                        b'.' | b'0'..=b'9' => "ICONST",
                        _ => atom.as_str(),
                    }
                    .to_owned(),
                );
                continue;
            }
            let t = &sql[pair[0]..pair[1]];
            if pair[1] == sql.len() {
                if t.starts_with("--")
                    || scan.open() && (pair[0] < pending.len() || !t.starts_with(['"', '\'']))
                {
                    return c;
                }
                if scan.open() || letter(t) {
                    c.prefix = t.into();
                    break;
                }
            }
            if !t.trim().is_empty() && !t.starts_with("--") && !t.starts_with("/*") {
                tokens.push(if letter(t) {
                    t.to_ascii_lowercase()
                } else {
                    t.into()
                })
            }
        }
        if tokens.iter().any(|t| t == ";") {
            return c;
        }
        if state == "LOCKED" && tokens.first().is_some_and(|v| v == "begin") {
            c.local(&[&format!("BEGIN_{}", tokens[1..].join("_"))]);
            return c;
        }
        if state != "TX" {
            let word = if state == "FAILED" {
                "ROLLBACK"
            } else {
                "BEGIN"
            };
            if tokens.is_empty() && word.starts_with(&c.prefix.to_ascii_uppercase()) {
                c.words.push(word.into())
            }
            return c;
        }
        if tokens.is_empty() {
            c.local(&["START"]);
            return c;
        }
        if matches!(tokens[0].as_str(), "commit" | "end" | "abort" | "begin") {
            return c;
        }
        if tokens[0] == "rollback" && tokens.len() == 1 {
            c.local(&["ROLLBACK"]);
            return c;
        }
        // A placeholder lets us parse an existing FROM to the right of the cursor.
        let cursor = tokens.len();
        tokens.push("IDENT".into());
        if !right.is_empty() && tokens.iter().any(|t| t == "select") && !c.prefix.starts_with('\'')
        {
            let mut offsets = Vec::new();
            Scanner::default().scan_tokens(right, false, &mut Vec::new(), Some(&mut offsets));
            offsets.push(right.len());
            for pair in offsets.windows(2) {
                let t = &right[pair[0]..pair[1]];
                if t == ";" {
                    break;
                }
                if tokens.len() == cursor + 1 && !t.eq_ignore_ascii_case("from") {
                    continue;
                }
                if !t.trim().is_empty() && !t.starts_with("--") && !t.starts_with("/*") {
                    tokens.push(if letter(t) {
                        t.to_ascii_lowercase()
                    } else {
                        t.into()
                    })
                }
            }
        }
        let (words, hints) =
            crate::grammar::predict(&tokens, cursor, &c.prefix.to_ascii_lowercase());
        c.words = words;
        c.context(&tokens, &hints, cursor);
        if c.prefix.starts_with('\'') && c.column.is_empty() {
            c.kind = ""
        }
        c
    }

    fn context(&mut self, t: &[String], h: &[&'static str], n: usize) {
        let at = |i: usize| t.get(i).map_or("", String::as_str);
        let last = at(n - 1);
        let mut role = h[n];
        let has = |word: &str| t[..n].iter().any(|v| v == word);
        if matches!(at(0), "grant" | "revoke") && (n == 1 || last == "," && !has("on")) {
            self.words.clear();
            self.local(&["PRIVILEGE"]);
            return;
        }
        if t[0] == "explain" && at(1) == "(" && matches!(last, "(" | ",") && !has(")") {
            self.words.clear();
            self.local(&["EXPLAIN"]);
            return;
        }
        if n >= 3
            && matches!(at(0), "alter" | "create")
            && matches!(at(1), "role" | "user")
            && role != "role"
        {
            self.local(&["ROLE"])
        }
        if matches!(role, "setting" | "role" | "cursor" | "type") {
            self.kind = role;
            return;
        }
        if t[0] == "set" {
            if n == 2 && last == "local" {
                self.kind = "setting";
                return;
            }
            if matches!(last, "role" | "authorization") {
                self.kind = "role";
                return;
            }
            if has("search_path") && matches!(last, "to" | "=" | ",") {
                self.kind = "schema";
                return;
            }
        }
        if matches!(role, "name" | "object" | "relation" | "function") {
            let mut j = n - 1;
            while j > 0 && matches!(at(j), "exists" | "if" | "concurrently" | "only") {
                j -= 1
            }
            let objects = [
                "schema",
                "database",
                "tablespace",
                "language",
                "extension",
                "sequence",
                "view",
                "index",
                "procedure",
                "function",
            ];
            if let Some(kind) = objects.into_iter().find(|&v| v == t[j]) {
                if t[0] != "create" || j > 2 {
                    self.kind = kind
                }
                return;
            }
            match at(j) {
                "domain" | "type" => {
                    self.kind = "type";
                    return;
                }
                "execute" | "deallocate" => {
                    self.kind = "prepared";
                    return;
                }
                "call" => {
                    self.kind = "procedure";
                    return;
                }
                "using" if role == "name" => {
                    self.kind = "method";
                    return;
                }
                _ => (),
            }
        }
        let (mut sources, mut local) = query_sources(t, h, n);
        if role == "relation" && self.projected(local.values().map(|p| p.name)) {
            return;
        }
        if matches!(role, "relation" | "object") {
            if t[0] != "create" || last != "table" {
                self.kind = "relation"
            }
            return;
        }
        let mut qualifier = String::new();
        if last == "." && n >= 2 {
            qualifier = identifier(at(n - 2));
            if matches!(h[n - 2], "relation" | "object" | "type" | "function") {
                self.kind = if n >= 3 && at(n - 3) == "call" {
                    "procedure"
                } else if h[n - 2] == "object" {
                    "relation"
                } else {
                    h[n - 2]
                };
                self.schema = qualifier;
                return;
            }
        }
        if role == "function" && sources.is_empty() {
            self.kind = "function";
            return;
        }
        if role == "name"
            && sources.len() == 2
            && matches!(last, "(" | ",")
            && let Some(open) = t[..n].iter().rposition(|v| v == "(")
            && open > 0
            && at(open - 1) == "using"
        {
            role = "column";
            let mut j = sources[1];
            if at(j + 1) == "." {
                self.join_schema = identifier(at(j));
                j += 2
            }
            self.join_table = identifier(at(j));
            self.used = t[open + 1..n]
                .iter()
                .filter(|v| *v != ",")
                .map(|v| identifier(v))
                .collect();
        }
        if role == "column"
            && sources.len() > 1
            && let Some(&j) = sources.last()
            && j > 0
            && at(j - 1) == "references"
        {
            sources = vec![j]
        }
        if role == "name" {
            match last {
                "constraint" => self.kind = "constraint",
                "trigger" => self.kind = "trigger",
                "column" | "alter" | "rename" | "drop" => role = "column",
                _ => return,
            }
        }
        if role == "expression" {
            let lhs = if matches!(last, "(" | ",") {
                t[..n]
                    .iter()
                    .rposition(|v| v == "(" || v == ")")
                    .filter(|&i| i >= 2 && at(i) == "(" && at(i - 1) == "in")
                    .and_then(|i| i.checked_sub(if at(i - 2) == "not" { 3 } else { 2 }))
            } else if n >= 2 && matches!(last, "=" | "<>" | "!=" | ">" | "<" | "<=" | ">=") {
                Some(n - 2)
            } else {
                None
            };
            if let Some(lhs) = lhs {
                self.column = identifier(at(lhs));
                if lhs >= 2 && at(lhs - 1) == "." {
                    qualifier = identifier(at(lhs - 2))
                }
            }
        }
        let mut matches = 0;
        for mut j in sources {
            let mut schema = String::new();
            if at(j + 1) == "." {
                schema = identifier(at(j));
                j += 2
            }
            let table = identifier(at(j));
            if table.is_empty() {
                continue;
            }
            j += 1;
            if at(j) == "as" {
                j += 1
            }
            if !qualifier.is_empty() && qualifier != table && qualifier != identifier(at(j)) {
                continue;
            }
            self.schema = schema;
            self.table = table;
            matches += 1;
            if matches!(role, "column" | "insert") {
                break;
            }
        }
        if matches != 1 {
            self.kind = "";
            self.column.clear();
            self.table.clear();
            if (role == "expression" || role == "attribute" && !qualifier.is_empty())
                && self.prefix.len() >= 2
                && self.words.is_empty()
            {
                self.kind = "function";
                self.schema = qualifier
            }
            return;
        }
        if self.schema.is_empty()
            && let Some(p) = local.remove(&self.table)
        {
            if p.table.is_empty() {
                self.column.clear();
                self.projected(p.columns.into_iter());
                return;
            }
            self.schema = p.schema;
            self.table = p.table;
        }
        if role == "insert" || role == "expression" && matches!(last, "(" | ",") && has("values") {
            self.used = (0..n)
                .filter(|&i| h[i] == "insert")
                .map(|i| identifier(at(i)))
                .collect();
            if role == "expression" && !self.used.is_empty() {
                self.column = Self::values_column(&t[..n], &self.used);
                if self.column.is_empty() && !has("returning") && !has("conflict") {
                    return;
                }
                self.used.clear();
            }
        }
        if matches!(
            role,
            "expression" | "column" | "attribute" | "insert" | "function"
        ) {
            self.kind = "column";
            if role == "expression"
                && self.column.is_empty()
                && self.prefix.len() >= 2
                && self.words.is_empty()
            {
                self.kind = "expression"
            }
        }
    }

    fn values_column(t: &[String], columns: &[String]) -> String {
        // Only top-level commas advance the target column. Reset for each row.
        let Some(start) = t.iter().position(|v| v == "values") else {
            return String::new();
        };
        let (mut depth, mut index) = (0, 0);
        for word in &t[start + 1..] {
            match word.as_str() {
                "(" => {
                    depth += 1;
                    if depth == 1 {
                        index = 0
                    }
                }
                ")" => depth -= 1,
                "," if depth == 1 => index += 1,
                _ => (),
            }
        }
        if depth == 1 && index < columns.len() && matches!(t.last().unwrap().as_str(), "(" | ",") {
            return columns[index].clone();
        }
        String::new()
    }

    fn candidates(self, db: &mut Connection) -> rustyline::Result<Vec<String>> {
        if self.kind.is_empty() || db.state() != "TX" {
            return Ok(self.words);
        }
        let (prefix, quote) = if !self.column.is_empty() {
            (String::new(), "")
        } else if let Some(name) = self.prefix.strip_prefix('"') {
            (name.replace("\"\"", "\""), "\"")
        } else {
            (self.prefix.to_ascii_lowercase(), "")
        };
        let params = [
            self.schema,
            self.table,
            self.column.clone(),
            prefix,
            quote.into(),
            self.kind.into(),
            self.join_schema,
            self.join_table,
        ];
        let mut rows = Vec::new();
        let tag = db
            .client
            .exchange(
                SQL,
                &params,
                &db.output,
                Request::Internal,
                None,
                Some(Capture::Completion(&mut rows)),
            )
            .map_err(|e| ReadlineError::Io(std::io::Error::other(e.to_string())))?;
        if tag.is_none() && db.state() != "LOCKED" {
            db.failed = true;
            return Err(ReadlineError::Interrupted);
        }
        if db.state() != "TX" {
            return Err(ReadlineError::Io(std::io::Error::other(
                "unexpected state after completion",
            )));
        }
        if rows.len() > 100 {
            return Ok(self.words);
        }
        let mut matches = Vec::new();
        for word in rows {
            if word.chars().any(char::is_control) {
                continue;
            }
            if !self.column.is_empty() {
                if !word.starts_with(&self.prefix)
                    && !word.starts_with(&format!("'{}", self.prefix))
                {
                    continue;
                }
            } else if self.used.contains(&identifier(&word)) {
                continue;
            }
            matches.push(word)
        }
        Ok(if matches.is_empty() {
            self.words
        } else {
            matches
        })
    }
}

pub type Editor = rustyline::Editor<SqlPrompt, rustyline::history::DefaultHistory>;

// Only the SQL prompt temporarily owns the connection. Other prompts have no helper.
pub struct SqlPrompt {
    pub db: RefCell<Option<Connection>>,
    pub pending: String,
    pub bound: bool,
    pub resume: RefCell<Option<(String, usize)>>,
}
impl Helper for SqlPrompt {}
impl Validator for SqlPrompt {}
impl Highlighter for SqlPrompt {}
impl Hinter for SqlPrompt {
    type Hint = String;
}
impl Completer for SqlPrompt {
    type Candidate = String;
    fn complete(
        &self,
        line: &str,
        pos: usize,
        _: &Context<'_>,
    ) -> rustyline::Result<(usize, Vec<String>)> {
        let mut slot = self.db.borrow_mut();
        let db = slot.as_mut().unwrap();
        let c = Completion::at(
            &self.pending,
            &line[..pos],
            &line[pos..],
            db.state(),
            self.bound,
        );
        let start = pos.saturating_sub(c.prefix.len());
        match c.candidates(db) {
            Err(ReadlineError::Interrupted) => {
                self.resume.replace(Some((line.into(), pos)));
                Err(ReadlineError::Interrupted)
            }
            result => {
                let mut words = result?;
                // Keep a closing quote already present to the right of the cursor.
                if let [word] = words.as_mut_slice()
                    && let Some(quote @ ('\'' | '"')) = line[pos..].chars().next()
                    && word.starts_with(quote)
                    && word.ends_with(quote)
                {
                    word.pop();
                }
                Ok((start, words))
            }
        }
    }
}
