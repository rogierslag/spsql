package main

import "strings"

// Scan complete physical lines, preserving the original SQL for PostgreSQL.
// Keep the full BEGIN clause for the isolation allowlist. Never split a batch.
type scanner struct {
	quote                         byte
	escape                        bool
	continuedEscape               bool
	dollar                        string
	depth                         int
	first, second                 string
	explainsExecute, watchWrite   bool
	setsIsolation, pendingSetting bool
	ended                         bool
}

func (s *scanner) open() bool { return s.quote != 0 || s.dollar != "" || s.depth > 0 }
func (s *scanner) token(t string) {
	// Unicode case folding can turn a non-keyword such as COMMıT into COMMIT.
	if strings.IndexFunc(t, func(r rune) bool { return r >= 128 }) >= 0 {
		t = "?"
	}
	// EXPLAIN options can span several tokens before EXECUTE.
	if s.first == "EXPLAIN" && strings.EqualFold(t, "EXECUTE") {
		s.explainsExecute = true
	}
	if s.first == "SELECT" || s.first == "WITH" {
		switch strings.ToUpper(t) {
		case "INTO", "INSERT", "UPDATE", "DELETE", "MERGE":
			s.watchWrite = true
		}
	}
	if s.first == "" {
		s.first = strings.ToUpper(t)
	} else if s.first == "BEGIN" && s.ended {
		s.second = "?"
	} else if s.second == "" {
		s.second = strings.ToUpper(t)
		s.pendingSetting = s.first == "SET" && (s.second == "LOCAL" || s.second == "SESSION")
		s.setsIsolation = s.first == "SET" && s.second == "TRANSACTION_ISOLATION"
	} else if s.pendingSetting {
		s.setsIsolation = strings.EqualFold(t, "TRANSACTION_ISOLATION")
		s.pendingSetting = false
	} else if s.first == "SET" && s.second == "TRANSACTION" {
		// ISOLATION can follow another transaction mode, such as READ ONLY.
		s.setsIsolation = s.setsIsolation || strings.EqualFold(t, "ISOLATION")
	} else if s.first == "BEGIN" && len(s.second) <= len("ISOLATION LEVEL READ UNCOMMITTED") {
		s.second += " " + strings.ToUpper(t)
	}
	s.ended = false
	s.continuedEscape = false
}
func letter(c byte) bool {
	return c == '_' || c >= 128 || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}
func ident(c byte) bool { return letter(c) || c >= '0' && c <= '9' }

// line includes a trailing newline, so a backslash can escape it.
func (s *scanner) feed(line string) bool {
	complete, _ := s.scanLine(line, false, nil)
	return complete
}

func (s *scanner) scanLine(line string, interactive bool, refs *[]int) (bool, int) {
	return s.scanTokens(line, interactive, refs, nil)
}

func (s *scanner) scanTokens(line string, interactive bool, refs, starts *[]int) (bool, int) {
	for i := 0; i < len(line); {
		if starts != nil && !s.open() {
			*starts = append(*starts, i)
		}
		c := line[i]
		var next byte
		if i+1 < len(line) {
			next = line[i+1]
		}
		switch {
		case s.depth > 0:
			switch {
			case c == '/' && next == '*':
				s.depth++
				i += 2
			case c == '*' && next == '/':
				s.depth--
				i += 2
			default:
				i++
			}
		case s.dollar != "":
			n := strings.Index(line[i:], s.dollar)
			if n < 0 {
				return false, len(line)
			}
			i += n + len(s.dollar)
			s.dollar = ""
		case s.quote != 0:
			i++
			if c == '\\' && s.escape {
				i++
			} else if c == s.quote {
				if next == c {
					i++
				} else {
					s.continuedEscape = s.escape
					s.quote = 0
				}
			}
		case c == '-' && next == '-':
			i += 2
			for i < len(line) && line[i] != '\n' && line[i] != '\r' {
				i++
			}
		case c == '/' && next == '*':
			s.continuedEscape = false
			s.depth = 1
			i += 2
		case strings.IndexByte(" \t\r\n\f\v", c) >= 0:
			i++
		case c == ':' && next == ':':
			s.token("?")
			i += 2
		case refs != nil && c == ':' && (ident(next) || next == '\'' || next == '"'):
			*refs = append(*refs, i)
			s.token("?")
			i++
		case interactive && c == '\\':
			return true, i
		case c == ';':
			if s.ended {
				s.token(";")
			}
			s.continuedEscape = false
			s.ended = true
			i++
		case c == '\'' || c == '"':
			// PostgreSQL concatenates adjacent string literals across newlines.
			continued := s.continuedEscape
			s.token("?")
			s.quote = c
			s.escape = c == '\'' && (continued || i > 0 && (line[i-1] == 'e' || line[i-1] == 'E') && (i == 1 || !ident(line[i-2]) && line[i-2] != '$'))
			i++
		case c == '$' && (next == '$' || letter(next)):
			j := i + 1
			for j < len(line) && ident(line[j]) {
				j++
			}
			s.token("?")
			if j < len(line) && line[j] == '$' {
				s.dollar = line[i : j+1]
				i = j + 1
			} else {
				i++
			}
		case letter(c):
			j := i + 1
			for j < len(line) && (ident(line[j]) || line[j] == '$') {
				j++
			}
			s.token(line[i:j])
			i = j
		default:
			s.token("?")
			i++
		}
	}
	return s.ended && !s.open(), len(line)
}

func (s scanner) begin() string {
	if s.first != "BEGIN" {
		return ""
	}
	switch s.second {
	case "":
		return "BEGIN"
	case "ISOLATION LEVEL READ UNCOMMITTED", "ISOLATION LEVEL READ COMMITTED",
		"ISOLATION LEVEL REPEATABLE READ", "ISOLATION LEVEL SERIALIZABLE":
		return "BEGIN " + s.second
	}
	return ""
}

func (s scanner) command() string {
	if s.second == "" {
		return s.first
	}
	return ""
}

func (s scanner) watchable() bool {
	switch s.first {
	case "SELECT", "WITH", "TABLE", "VALUES":
		return !s.watchWrite
	}
	return false
}

func (s scanner) allowed() bool {
	switch s.first {
	case "ROLLBACK":
		return s.second == "TO"
	case "SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "VALUES", "TABLE", "SHOW", "EXPLAIN", "MERGE", "TRUNCATE", "CREATE", "ALTER", "DROP",
		"SAVEPOINT", "RELEASE", "COMMENT", "GRANT", "REVOKE", "LOCK", "ANALYZE", "ANALYSE", "REFRESH", "REINDEX", "CLUSTER", "DECLARE", "FETCH", "MOVE", "CLOSE", "CALL", "DO", "SET", "RESET", "NOTIFY", "LISTEN", "UNLISTEN", "SECURITY", "IMPORT", "PREPARE", "EXECUTE", "DEALLOCATE":
		return s.first != "PREPARE" || s.second != "TRANSACTION"
	}
	return false
}
