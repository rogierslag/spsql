// Scan physical lines without rewriting SQL or splitting batches.
#[derive(Default, Debug, Clone)]
pub struct Scanner {
    quote: u8,
    escape: bool,
    continued_escape: bool,
    dollar: Vec<u8>,
    depth: usize,
    first: String,
    second: String,
    explains_execute: bool,
    watch_write: bool,
    pub sets_isolation: bool,
    pending_setting: bool,
    ended: bool,
}
fn letter(c: u8) -> bool {
    c.is_ascii_alphabetic() || c == b'_' || c >= 128
}
fn ident(c: u8) -> bool {
    letter(c) || c.is_ascii_digit()
}
impl Scanner {
    pub fn open(&self) -> bool {
        self.quote != 0 || !self.dollar.is_empty() || self.depth > 0
    }
    pub fn empty(&self) -> bool {
        self.first.is_empty() && !self.open()
    }
    fn token(&mut self, word: &str) {
        // EXPLAIN options can span several tokens before EXECUTE.
        if self.first == "EXPLAIN" && word.eq_ignore_ascii_case("EXECUTE") {
            self.explains_execute = true;
        }
        if matches!(self.first.as_str(), "SELECT" | "WITH")
            && ["INTO", "INSERT", "UPDATE", "DELETE", "MERGE"]
                .iter()
                .any(|k| word.eq_ignore_ascii_case(k))
        {
            self.watch_write = true;
        }
        if self.first.is_empty() {
            self.first = word.to_ascii_uppercase()
        } else if self.first == "BEGIN" && self.ended {
            self.second = "?".into();
        } else if self.second.is_empty() {
            self.second = word.to_ascii_uppercase();
            self.pending_setting =
                self.first == "SET" && matches!(self.second.as_str(), "LOCAL" | "SESSION");
            self.sets_isolation = self.first == "SET" && self.second == "TRANSACTION_ISOLATION";
        } else if self.pending_setting {
            self.sets_isolation = word.eq_ignore_ascii_case("TRANSACTION_ISOLATION");
            self.pending_setting = false;
        } else if self.first == "SET" && self.second == "TRANSACTION" {
            // ISOLATION can follow another transaction mode, such as READ ONLY.
            self.sets_isolation |= word.eq_ignore_ascii_case("ISOLATION");
        } else if self.first == "BEGIN"
            && self.second.len() <= "ISOLATION LEVEL READ UNCOMMITTED".len()
        {
            // Only BEGIN needs the rest of the clause for the isolation allowlist.
            self.second.push(' ');
            self.second.push_str(&word.to_ascii_uppercase());
        }
        self.ended = false;
        self.continued_escape = false;
    }
    // Include the newline so a backslash in an escape string can consume it.
    pub fn feed(&mut self, line: &str) -> bool {
        self.scan_line(line, false, &mut Vec::new()).0
    }
    pub fn scan_line(
        &mut self,
        line: &str,
        interactive: bool,
        refs: &mut Vec<usize>,
    ) -> (bool, usize) {
        self.scan_tokens(line, interactive, refs, None)
    }
    pub fn scan_tokens(
        &mut self,
        line: &str,
        interactive: bool,
        refs: &mut Vec<usize>,
        mut starts: Option<&mut Vec<usize>>,
    ) -> (bool, usize) {
        let b = line.as_bytes();
        let mut i = 0;
        while i < b.len() {
            if let Some(offsets) = &mut starts
                && !self.open()
            {
                offsets.push(i);
            }
            let c = b[i];
            let next = b.get(i + 1).copied().unwrap_or(0);
            if self.depth > 0 {
                match (c, next) {
                    (b'/', b'*') => {
                        self.depth += 1;
                        i += 2
                    }
                    (b'*', b'/') => {
                        self.depth -= 1;
                        i += 2
                    }
                    _ => i += 1,
                }
            } else if !self.dollar.is_empty() {
                if b[i..].starts_with(&self.dollar) {
                    i += self.dollar.len();
                    self.dollar.clear()
                } else {
                    i += 1
                }
            } else if self.quote != 0 {
                i += 1;
                if self.escape && c == b'\\' {
                    i += 1
                } else if c == self.quote {
                    if next == c {
                        i += 1
                    } else {
                        self.continued_escape = self.escape;
                        self.quote = 0
                    }
                }
            } else {
                match c {
                    b'-' if next == b'-' => {
                        i += 2;
                        while i < b.len() && !matches!(b[i], b'\n' | b'\r') {
                            i += 1
                        }
                    }
                    b'/' if next == b'*' => {
                        self.continued_escape = false;
                        self.depth = 1;
                        i += 2
                    }
                    b' ' | b'\t' | b'\n' | b'\r' | 12 | 11 => i += 1,
                    b'\\' if interactive => return (true, i),
                    b':' if next == b':' => {
                        self.token("?");
                        i += 2
                    }
                    b':' if ident(next) || matches!(next, b'\'' | b'"') => {
                        refs.push(i);
                        self.token("?");
                        i += 1
                    }
                    b';' => {
                        if self.ended {
                            self.token(";")
                        }
                        self.continued_escape = false;
                        self.ended = true;
                        i += 1
                    }
                    b'\'' | b'"' => {
                        // PostgreSQL concatenates adjacent string literals across newlines.
                        let continued = self.continued_escape;
                        self.token("?");
                        self.quote = c;
                        self.escape = c == b'\''
                            && (continued
                                || i > 0
                                    && matches!(b[i - 1], b'e' | b'E')
                                    && (i == 1 || !ident(b[i - 2]) && b[i - 2] != b'$'));
                        i += 1;
                    }
                    b'$' if next == b'$' || letter(next) => {
                        let mut j = i + 1;
                        while j < b.len() && ident(b[j]) {
                            j += 1
                        }
                        self.token("?");
                        if b.get(j) == Some(&b'$') {
                            self.dollar = b[i..=j].to_vec();
                            i = j + 1
                        } else {
                            i += 1
                        }
                    }
                    _ if letter(c) => {
                        let start = i;
                        while i < b.len() && (ident(b[i]) || b[i] == b'$') {
                            i += 1
                        }
                        self.token(&line[start..i])
                    }
                    _ => {
                        self.token("?");
                        i += 1
                    }
                }
            }
        }
        (self.ended && !self.open(), line.len())
    }
    pub fn begin(&self) -> Option<&'static str> {
        if self.first != "BEGIN" {
            return None;
        }
        match self.second.as_str() {
            "" => Some("BEGIN"),
            "ISOLATION LEVEL READ UNCOMMITTED" => Some("BEGIN ISOLATION LEVEL READ UNCOMMITTED"),
            "ISOLATION LEVEL READ COMMITTED" => Some("BEGIN ISOLATION LEVEL READ COMMITTED"),
            "ISOLATION LEVEL REPEATABLE READ" => Some("BEGIN ISOLATION LEVEL REPEATABLE READ"),
            "ISOLATION LEVEL SERIALIZABLE" => Some("BEGIN ISOLATION LEVEL SERIALIZABLE"),
            _ => None,
        }
    }
    pub fn command(&self) -> &str {
        if self.second.is_empty() {
            &self.first
        } else {
            ""
        }
    }
    pub fn watchable(&self) -> bool {
        !self.watch_write && matches!(self.first.as_str(), "SELECT" | "WITH" | "TABLE" | "VALUES")
    }
    pub fn bindable(&self) -> bool {
        match self.first.as_str() {
            "ROLLBACK" | "SAVEPOINT" | "RELEASE" => false,
            "SET" => !matches!(self.second.as_str(), "TRANSACTION" | "SESSION"),
            _ => self.allowed(),
        }
    }
    // The SQL stays the same when the statement named by EXECUTE is replaced.
    pub fn preparable(&self) -> bool {
        self.bindable() && self.first != "EXECUTE" && !self.explains_execute
    }
    pub fn allowed(&self) -> bool {
        match self.first.as_str() {
            "ROLLBACK" => self.second == "TO",
            "PREPARE" => self.second != "TRANSACTION",
            "SELECT" | "INSERT" | "UPDATE" | "DELETE" | "WITH" | "VALUES" | "TABLE" | "SHOW"
            | "EXPLAIN" | "MERGE" | "TRUNCATE" | "CREATE" | "ALTER" | "DROP" | "SAVEPOINT"
            | "RELEASE" | "COMMENT" | "GRANT" | "REVOKE" | "LOCK" | "ANALYZE" | "ANALYSE"
            | "REFRESH" | "REINDEX" | "CLUSTER" | "DECLARE" | "FETCH" | "MOVE" | "CLOSE"
            | "CALL" | "DO" | "SET" | "RESET" | "NOTIFY" | "LISTEN" | "UNLISTEN" | "SECURITY"
            | "IMPORT" | "EXECUTE" | "DEALLOCATE" => true,
            _ => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn statements() {
        for (line, complete, allowed, command) in [
            ("/* comment */ COMMIT; -- ok", true, false, "COMMIT"),
            ("END;", true, false, "END"),
            ("PREPARE /* x */ TRANSACTION 'tx';", true, false, ""),
            ("COPY checks FROM STDIN;", true, false, ""),
            ("DELETE FROM t -- comment;", false, true, ""),
            ("SELECT(1);", true, true, ""),
            ("SELECT $x$foo;", false, true, ""),
            ("COMMIT; DELETE FROM t;", true, false, ""),
            ("ROLLBACK TO x;", true, true, ""),
        ] {
            let mut scan = Scanner::default();
            assert_eq!(scan.feed(line), complete, "{line}");
            assert_eq!(scan.allowed(), allowed, "{line}");
            assert_eq!(scan.command(), command, "{line}");
        }
    }
}
