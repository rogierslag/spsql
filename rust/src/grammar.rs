// Generated from PostgreSQL's gram.y by tools/completion_grammar.py.
// Completion only. Never use parser predictions to authorize execution.
use std::{collections::HashMap, sync::LazyLock};

struct Row {
    fallback: i32,
    hint: &'static str,
    groups: Vec<usize>,
}
struct Grammar {
    tokens: HashMap<&'static str, usize>,
    keywords: Vec<&'static str>,
    rules: Vec<(usize, usize)>,
    groups: Vec<HashMap<usize, i32>>,
    states: Vec<Row>,
}

static SYNTAX: LazyLock<Grammar> = LazyLock::new(|| {
    let mut lines = include_str!("../../go/grammar.txt").lines();
    let mut tokens = HashMap::new();
    let mut keywords = Vec::new();
    let mut names = lines.next().unwrap().split_ascii_whitespace();
    while let Some(word) = names.next() {
        tokens.insert(word, names.next().unwrap().parse().unwrap());
        if word.as_bytes()[0].is_ascii_lowercase() {
            keywords.push(word)
        }
    }
    let mut pairs = lines.next().unwrap().split_ascii_whitespace();
    let mut rules = Vec::new();
    while let Some(lhs) = pairs.next() {
        rules.push((lhs.parse().unwrap(), pairs.next().unwrap().parse().unwrap()))
    }
    let count = lines.next().unwrap().parse().unwrap();
    let groups = lines
        .by_ref()
        .take(count)
        .map(|line| {
            let mut group = HashMap::new();
            let mut items = line.split_ascii_whitespace();
            while let Some(symbol) = items.next() {
                group.insert(
                    symbol.parse().unwrap(),
                    items.next().unwrap().parse().unwrap(),
                );
            }
            group
        })
        .collect();
    let states = lines
        .map(|line| {
            let mut items = line.split_ascii_whitespace();
            Row {
                fallback: items.next().unwrap().parse().unwrap(),
                hint: items.next().unwrap(),
                groups: items.map(|i| i.parse().unwrap()).collect(),
            }
        })
        .collect();
    Grammar {
        tokens,
        keywords,
        rules,
        groups,
        states,
    }
});

impl Grammar {
    fn action(&self, row: &Row, symbol: usize) -> i32 {
        row.groups
            .iter()
            .find_map(|&g| self.groups[g].get(&symbol))
            .copied()
            .unwrap_or(row.fallback)
    }
    // Reduce until the next token can shift. No PostgreSQL semantic actions run.
    fn shift(&self, stack: &mut Vec<usize>, token: usize) -> Option<&'static str> {
        loop {
            let row = &self.states[*stack.last()?];
            let action = self.action(row, token);
            if action == 0 {
                return None;
            }
            if action > 0 {
                stack.push(action as usize);
                return Some(row.hint);
            }
            let (lhs, len) = self.rules[(-action) as usize];
            stack.truncate(stack.len() - len);
            let next = self.action(&self.states[*stack.last()?], lhs);
            if next <= 0 {
                return None;
            }
            stack.push(next as usize);
        }
    }
    fn symbol(&self, t: &str, next: &str) -> usize {
        let word = match (t, next) {
            ("not", "between" | "in" | "like" | "ilike" | "similar") => "NOT_LA",
            ("nulls", "first" | "last") => "NULLS_LA",
            ("with", "time" | "ordinality") => "WITH_LA",
            ("without", "time") => "WITHOUT_LA",
            ("format", "json") => "FORMAT_LA",
            _ if t.as_bytes()[0].is_ascii_digit() => "ICONST",
            _ if t.starts_with(['\'', '$']) => "SCONST",
            _ => t,
        };
        self.tokens.get(word).copied().unwrap_or_else(|| {
            let b = t.as_bytes()[0];
            self.tokens[if b.is_ascii_alphabetic() || b >= 128 || matches!(b, b'_' | b'"') {
                "IDENT"
            } else {
                "Op"
            }]
        })
    }
}

// Predict next keywords, ignoring grammar paths that only treat a keyword as
// an identifier. Keep each name's grammar role for catalog completion.
pub fn predict(t: &[String], cursor: usize, prefix: &str) -> (Vec<String>, Vec<&'static str>) {
    let g = &*SYNTAX;
    let mut hints = vec![""; t.len()];
    let mut stack = vec![0];
    let mut words = vec![];
    for i in 0..t.len() {
        if i == cursor {
            for &word in &g.keywords {
                if !word.starts_with(prefix) {
                    continue;
                }
                for name in [word, &format!("{}_LA", word.to_ascii_uppercase())] {
                    let Some(&id) = g.tokens.get(name) else {
                        continue;
                    };
                    let mut trial = stack.clone();
                    if g.shift(&mut trial, id).is_some()
                        && g.states[*trial.last().unwrap()].hint != "identifier"
                    {
                        words.push(word.to_ascii_uppercase());
                        break;
                    }
                }
            }
        }
        let next = t.get(i + 1).map_or("", String::as_str);
        let word = t[i].as_str();
        let token = if i + 1 == cursor
            && matches!(word, "nulls" | "not" | "with" | "without" | "format")
            && g.shift(&mut stack.clone(), g.tokens[word]).is_none()
        {
            g.tokens[format!("{}_LA", word.to_ascii_uppercase()).as_str()]
        } else {
            g.symbol(word, next)
        };
        let Some(hint) = g.shift(&mut stack, token) else {
            break;
        };
        if token == g.tokens["IDENT"] || g.states[*stack.last().unwrap()].hint == "identifier" {
            hints[i] = hint;
        }
    }
    (words, hints)
}
