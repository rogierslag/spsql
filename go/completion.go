package main

import (
	"context"
	_ "embed"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/chzyer/readline"
	"github.com/jackc/pgx/v5/pgconn"
)

//go:embed completion.txt
var completionWords string

//go:embed completion.sql
var completionSQL string

// The safety scanner only needs boundaries around words and quotes. For
// grammar prediction, coalesce numeric literals, parameters and operators.
//
//go:embed completion.regex
var atomPattern string
var completionAtom = regexp.MustCompile(strings.TrimSpace(atomPattern))

type completion struct {
	prefix                string
	words                 []string
	kind                  string
	schema, table, column string
	joinSchema, joinTable string
	used                  []string
}

func (c *completion) local(groups ...string) {
	for line := range strings.Lines(completionWords) {
		fields := strings.Fields(line)
		for _, group := range groups {
			if fields[0] != group {
				continue
			}
			for _, word := range fields[1:] {
				if strings.HasPrefix(word, c.prefix) || !strings.HasPrefix(word, "\\") && strings.HasPrefix(word, strings.ToUpper(c.prefix)) {
					c.words = append(c.words, word)
				}
			}
		}
	}
}

func identifier(t string) string {
	if len(t) >= 2 && strings.HasPrefix(t, "\"") && strings.HasSuffix(t, "\"") {
		return strings.ReplaceAll(t[1:len(t)-1], "\"\"", "\"")
	}
	if t != "" && letter(t[0]) {
		return t
	}
	return ""
}

// Reuse the statement scanner for comments, escaped quotes and dollar bodies.
// Only the token under the cursor is replaced. Never edit a previous line.
func completionAt(pending, left, right, state string, bound bool) (c completion) {
	if len(pending)+len(left)+len(right) > 65536 {
		return
	}
	sql := pending + left
	if strings.ContainsRune(sql+right, 0) {
		return
	}
	var scan scanner
	var starts []int
	_, end := scan.scanTokens(sql, true, nil, &starts)
	if end < len(sql) {
		c.prefix = sql[end:]
		if end < len(pending) || strings.ContainsAny(c.prefix, " \t\n") {
			return
		}
		if bound {
			c.local("BOUND")
			return
		}
		c.local("ALL", state)
		if pending != "" {
			c.words = slices.DeleteFunc(c.words, func(word string) bool { return word == "\\c" || word == "\\connect" || word == "\\password" })
		}
		if state != "FAILED" {
			c.local("READY")
		}
		return
	}
	if bound {
		return
	}
	var tokens []string
	starts = append(starts, len(sql))
	until := 0
	for i, start := range starts[:len(starts)-1] {
		if start < until {
			continue
		}
		if atom := completionAtom.FindString(sql[start:]); atom != "" {
			until = start + len(atom)
			if atom[0] == '$' {
				atom = "PARAM"
			} else if atom[0] == '.' || atom[0] >= '0' && atom[0] <= '9' {
				atom = "ICONST"
			}
			tokens = append(tokens, atom)
			continue
		}
		t := sql[start:starts[i+1]]
		if starts[i+1] == len(sql) {
			if strings.HasPrefix(t, "--") || scan.open() && (start < len(pending) || t[0] != '"' && t[0] != '\'') {
				return
			}
			if scan.open() || letter(t[0]) {
				c.prefix = t
				break
			}
		}
		if strings.TrimSpace(t) != "" && !strings.HasPrefix(t, "--") && !strings.HasPrefix(t, "/*") {
			if letter(t[0]) {
				t = strings.ToLower(t)
			}
			tokens = append(tokens, t)
		}
	}
	if slices.Contains(tokens, ";") {
		return
	}
	if state == "LOCKED" && len(tokens) > 0 && tokens[0] == "begin" {
		c.local("BEGIN_" + strings.Join(tokens[1:], "_"))
		return
	}
	if state != "TX" {
		if len(tokens) == 0 {
			word := "BEGIN"
			if state == "FAILED" {
				word = "ROLLBACK"
			}
			if strings.HasPrefix(word, strings.ToUpper(c.prefix)) {
				c.words = []string{word}
			}
		}
		return
	}
	if len(tokens) == 0 {
		c.local("START")
		return
	}
	if tokens[0] == "commit" || tokens[0] == "end" || tokens[0] == "abort" || tokens[0] == "begin" {
		return
	}
	if tokens[0] == "rollback" && len(tokens) == 1 {
		c.local("ROLLBACK")
		return
	}
	// Parse a placeholder at the cursor. An existing FROM to its right can
	// resolve names while editing the SELECT list.
	cursor := len(tokens)
	tokens = append(tokens, "IDENT")
	if right != "" && slices.Contains(tokens, "select") && !strings.HasPrefix(c.prefix, "'") {
		var tail scanner
		var offsets []int
		tail.scanTokens(right, false, nil, &offsets)
		offsets = append(offsets, len(right))
		for i, start := range offsets[:len(offsets)-1] {
			t := right[start:offsets[i+1]]
			if t == ";" {
				break
			}
			if len(tokens) == cursor+1 && !strings.EqualFold(t, "from") {
				continue
			}
			if strings.TrimSpace(t) == "" || strings.HasPrefix(t, "--") || strings.HasPrefix(t, "/*") {
				continue
			}
			if letter(t[0]) {
				t = strings.ToLower(t)
			}
			tokens = append(tokens, t)
		}
	}
	words, hints := syntax().predict(tokens, cursor, strings.ToLower(c.prefix))
	c.words = words
	c.context(tokens, hints, cursor)
	if strings.HasPrefix(c.prefix, "'") && c.column == "" {
		c.kind = ""
	}
	return
}

func (c *completion) context(t, h []string, n int) {
	at := func(i int) string {
		if i < 0 || i >= len(t) {
			return ""
		}
		return t[i]
	}
	last := at(n - 1)
	role := h[n]
	if t[0] == "grant" || t[0] == "revoke" {
		if n == 1 || last == "," && !slices.Contains(t[:n], "on") {
			c.words = nil
			c.local("PRIVILEGE")
			return
		}
	}
	if t[0] == "explain" && at(1) == "(" && (last == "(" || last == ",") && !slices.Contains(t[:n], ")") {
		c.words = nil
		c.local("EXPLAIN")
		return
	}
	if n >= 3 && (t[0] == "alter" || t[0] == "create") && (t[1] == "role" || t[1] == "user") && role != "role" {
		c.local("ROLE")
	}
	if role == "setting" || role == "role" || role == "cursor" || role == "type" {
		c.kind = role
		return
	}
	if n == 2 && t[0] == "set" && last == "local" {
		c.kind = "setting"
		return
	}
	if t[0] == "set" && (last == "role" || last == "authorization") {
		c.kind = "role"
		return
	}
	if t[0] == "set" && slices.Contains(t[:n], "search_path") && (last == "to" || last == "=" || last == ",") {
		c.kind = "schema"
		return
	}
	if role == "name" || role == "object" || role == "relation" || role == "function" {
		j := n - 1
		for j > 0 && slices.Contains([]string{"exists", "if", "concurrently", "only"}, t[j]) {
			j--
		}
		switch t[j] {
		case "schema", "database", "tablespace", "language", "extension", "sequence", "view", "index", "procedure", "function":
			if t[0] != "create" || j > 2 {
				c.kind = t[j]
			}
			return
		case "domain", "type":
			c.kind = "type"
			return
		case "execute", "deallocate":
			c.kind = "prepared"
			return
		case "call":
			c.kind = "procedure"
			return
		case "using":
			if role == "name" {
				c.kind = "method"
				return
			}
		}
	}
	sources, local := querySources(t, h, n)
	if role == "relation" && len(local) > 0 {
		var names []string
		for _, p := range local {
			names = append(names, p.name)
		}
		if c.projected(names) {
			return
		}
	}
	if role == "relation" || role == "object" {
		if t[0] != "create" || last != "table" {
			c.kind = "relation"
		}
		return
	}
	qualifier := ""
	if last == "." && n >= 2 {
		qualifier = identifier(at(n - 2))
		switch h[n-2] {
		case "relation", "object", "type", "function":
			c.kind = h[n-2]
			if c.kind == "object" {
				c.kind = "relation"
			}
			if at(n-3) == "call" {
				c.kind = "procedure"
			}
			c.schema = qualifier
			return
		}
	}
	if role == "function" && len(sources) == 0 {
		c.kind = "function"
		return
	}
	if role == "name" && len(sources) == 2 && (last == "(" || last == ",") {
		open := n - 1
		for open > 0 && t[open] != "(" {
			open--
		}
		if at(open-1) == "using" {
			role = "column"
			j := sources[1]
			if at(j+1) == "." {
				c.joinSchema = identifier(at(j))
				j += 2
			}
			c.joinTable = identifier(at(j))
			for _, word := range t[open+1 : n] {
				if word != "," {
					c.used = append(c.used, identifier(word))
				}
			}
		}
	}
	if role == "column" && len(sources) > 1 && at(sources[len(sources)-1]-1) == "references" {
		sources = sources[len(sources)-1:]
	}
	if role == "name" {
		switch last {
		case "constraint", "trigger":
			c.kind = last
		case "column", "alter", "rename", "drop":
			role = "column"
		default:
			return
		}
	}
	if role == "expression" {
		lhs := n - 2
		if last == "(" || last == "," {
			lhs = -1
			for i := n - 1; i >= 2; i-- {
				if t[i] == ")" {
					break
				}
				if t[i] == "(" {
					if at(i-1) == "in" {
						lhs = i - 2
						if at(lhs) == "not" {
							lhs--
						}
					}
					break
				}
			}
		} else if !slices.Contains([]string{"=", "<>", "!=", ">", "<", "<=", ">="}, last) {
			lhs = -1
		}
		if lhs >= 0 {
			c.column = identifier(at(lhs))
			if at(lhs-1) == "." {
				qualifier = identifier(at(lhs - 2))
			}
		}
	}
	matches := 0
	for _, i := range sources {
		j := i
		schema := ""
		if at(j+1) == "." {
			schema = identifier(at(j))
			j += 2
		}
		table := identifier(at(j))
		if table == "" {
			continue
		}
		j++
		if at(j) == "as" {
			j++
		}
		if qualifier != "" && qualifier != table && qualifier != identifier(at(j)) {
			continue
		}
		c.schema, c.table = schema, table
		matches++
		if role == "column" || role == "insert" {
			break
		}
	}
	if matches != 1 {
		c.kind, c.column, c.table = "", "", ""
		if (role == "expression" || role == "attribute" && qualifier != "") && len(c.prefix) >= 2 && len(c.words) == 0 {
			c.kind = "function"
			c.schema = qualifier
		}
		return
	}
	if p, ok := local[c.table]; ok && c.schema == "" {
		if p.table == "" {
			c.column = ""
			c.projected(p.columns)
			return
		}
		c.schema, c.table = p.schema, p.table
	}
	if role == "insert" || role == "expression" && (last == "(" || last == ",") && slices.Contains(t[:n], "values") {
		for i := 0; i < n; i++ {
			if h[i] == "insert" {
				c.used = append(c.used, identifier(t[i]))
			}
		}
		if role == "expression" && len(c.used) > 0 {
			c.column = valuesColumn(t[:n], c.used)
			if c.column == "" && !slices.Contains(t[:n], "returning") && !slices.Contains(t[:n], "conflict") {
				return
			}
		}
		if role == "expression" {
			c.used = nil
		}
	}
	switch role {
	case "expression", "column", "attribute", "insert", "function":
		c.kind = "column"
		if role == "expression" && c.column == "" && len(c.prefix) >= 2 && len(c.words) == 0 {
			c.kind = "expression"
		}
	}
}

// Track query scopes separately from expression parentheses. A closed
// subquery contributes its projected names, never its internal table aliases.
type projection struct {
	name          string
	columns       []string
	schema, table string
}

func querySources(t, h []string, n int) ([]int, map[string]projection) {
	type frame struct{ open, base, size int }
	var frames []frame
	var sources []int
	base := 0
	local := map[string]projection{}
	for i, word := range t {
		if i == n {
			continue
		}
		switch word {
		case "(":
			frames = append(frames, frame{i, base, len(sources)})
		case ")":
			if len(frames) == 0 {
				continue
			}
			f := frames[len(frames)-1]
			frames = frames[:len(frames)-1]
			if i > n && f.open < n {
				return sources[base:], local
			}
			sources = sources[:f.size]
			base = f.base
			start := f.open
			if len(frames) != 0 || start < 1 || start+1 >= i || t[start+1] != "select" {
				continue
			}
			var name string
			if start >= 2 && t[start-1] == "as" && h[start-2] == "name" {
				name = t[start-2]
			} else if t[start-1] == "from" || t[start-1] == "join" {
				j := i + 1
				if j < len(t) && t[j] == "as" {
					j++
				}
				if j >= len(t) || h[j] != "name" {
					continue
				}
				name = t[j]
				sources = append(sources, j)
			}
			if name == "" {
				continue
			}
			p := projection{name: name}
			depth := 0
			for j := start + 2; j <= i; j++ {
				if depth == 0 && (j == i || t[j] == "," || t[j] == "from") {
					if h[j-1] != "" && identifier(t[j-1]) != "" {
						p.columns = append(p.columns, t[j-1])
					}
					if t[j] == "," {
						continue
					}
					if t[j] == "from" && j == start+3 && t[j-1] == "*" && j+1 < i {
						p.table = identifier(t[j+1])
						if j+3 < i && t[j+2] == "." {
							p.schema, p.table = p.table, identifier(t[j+3])
						}
					}
					break
				}
				if t[j] == "(" {
					depth++
				} else if t[j] == ")" {
					depth--
				}
			}
			local[identifier(name)] = p
		case "select", "union", "except", "intersect":
			if i < n {
				base = len(sources)
			}
		}
		if h[i] == "relation" || h[i] == "object" {
			sources = append(sources, i)
		}
	}
	return sources[base:], local
}

func (c *completion) projected(names []string) bool {
	var matches []string
	for _, name := range names {
		if strings.HasPrefix(name, strings.ToLower(c.prefix)) || strings.HasPrefix(name, c.prefix) {
			if strings.IndexFunc(name, unicode.IsControl) < 0 {
				matches = append(matches, name)
			}
		}
	}
	if len(matches) == 0 || len(matches) > 100 {
		return false
	}
	slices.Sort(matches)
	c.words = slices.Compact(matches)
	return true
}

func valuesColumn(t, columns []string) string {
	// Only top-level commas advance the target column. Reset for each row.
	start := slices.Index(t, "values")
	if start < 0 {
		return ""
	}
	depth, index := 0, 0
	for _, word := range t[start+1:] {
		switch word {
		case "(":
			depth++
			if depth == 1 {
				index = 0
			}
		case ")":
			depth--
		case ",":
			if depth == 1 {
				index++
			}
		}
	}
	if depth == 1 && index < len(columns) && (t[len(t)-1] == "(" || t[len(t)-1] == ",") {
		return columns[index]
	}
	return ""
}

func (c *completion) candidates(db *pgconn.PgConn) ([]string, error) {
	if c.kind == "" || db.TxStatus() != 'T' {
		return c.words, nil
	}
	prefix, quote := strings.ToLower(c.prefix), ""
	if strings.HasPrefix(c.prefix, "\"") {
		prefix = strings.ReplaceAll(c.prefix[1:], "\"\"", "\"")
		quote = "\""
	}
	// Never send a partially typed string literal to the server.
	if c.column != "" {
		prefix = ""
	}
	params := [][]byte{[]byte(c.schema), []byte(c.table), []byte(c.column), []byte(prefix), []byte(quote), []byte(c.kind), []byte(c.joinSchema), []byte(c.joinTable)}
	result := db.ExecParams(context.Background(), completionSQL, params, nil, nil, nil).Read()
	if result.Err != nil {
		return nil, result.Err
	}
	if len(result.Rows) > 100 {
		return c.words, nil
	}
	var matches []string
	for _, row := range result.Rows {
		word := string(row[0])
		if strings.IndexFunc(word, unicode.IsControl) >= 0 {
			continue
		}
		if c.column != "" {
			if !strings.HasPrefix(word, c.prefix) && !strings.HasPrefix(word, "'"+c.prefix) {
				continue
			}
		} else if slices.Contains(c.used, identifier(word)) {
			continue
		}
		matches = append(matches, word)
	}
	if len(matches) > 0 {
		return matches, nil
	}
	return c.words, nil
}

// readline's built-in completer can only append. The listener also replaces
// prefixes that need an opening quote, leaving the suffix and cursor intact.
type tabEditor struct {
	input    *readline.CancelableStdin
	terminal *readline.Instance
	complete func(left, right string) (string, []string, error)
	fatal    error
}

func (*tabEditor) Do([]rune, int) ([][]rune, int) { return nil, 0 }
func (e *tabEditor) OnChange(line []rune, pos int, key rune) ([]rune, int, bool) {
	if e.fatal != nil || key != readline.CharTab {
		return nil, 0, false
	}
	if e.complete == nil {
		return []rune(string(line[:pos]) + "\t" + string(line[pos:])), pos + 1, true
	}
	prefix, words, err := e.complete(string(line[:pos]), string(line[pos:]))
	if err != nil {
		e.fatal = err
		// Tab leaves readline waiting for another key. Cancel its underlying
		// read and clear the line so EOF cannot submit the unfinished SQL.
		e.input.Close()
		return nil, 0, true
	}
	if len(words) == 0 {
		return nil, 0, false
	}
	common := []rune(words[0])
	if len(words) > 1 {
		fmt.Fprintln(e.terminal.Stderr(), strings.Join(words, "  "))
		for _, word := range words[1:] {
			i := 0
			for _, r := range word {
				if i == len(common) || common[i] != r {
					break
				}
				i++
			}
			common = common[:i]
		}
		if len(common) <= utf8.RuneCountInString(prefix) {
			return nil, 0, false
		}
	}
	// Keep a closing quote already present to the right of the cursor.
	if len(words) == 1 && pos < len(line) && len(common) > 1 && (line[pos] == '\'' || line[pos] == '"') && common[0] == line[pos] && common[len(common)-1] == line[pos] {
		common = common[:len(common)-1]
	}
	out := append([]rune(nil), line[:pos-utf8.RuneCountInString(prefix)]...)
	out = append(out, common...)
	return append(out, line[pos:]...), len(out), true
}
