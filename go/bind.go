package main

import (
	"context"
	"errors"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/jackc/pgx/v5/pgconn"
)

type binding struct {
	name, sql string
	params    [][]byte
}

// Values are text. A doubled quote inside a quoted argument is one quote.
func bindArgs(input string) ([][]byte, bool) {
	if strings.ContainsRune(input, '`') {
		return nil, false
	}
	var args [][]byte
	for input != "" {
		var value strings.Builder
		if input[0] == '\'' {
			input = input[1:]
			for {
				before, after, found := strings.Cut(input, "'")
				if !found {
					return nil, false
				}
				value.WriteString(before)
				input = after
				if !strings.HasPrefix(input, "'") {
					break
				}
				value.WriteByte('\'')
				input = input[1:]
			}
		} else {
			end := strings.IndexFunc(input, unicode.IsSpace)
			if end < 0 {
				end = len(input)
			}
			if strings.ContainsRune(input[:end], '\'') {
				return nil, false
			}
			value.WriteString(input[:end])
			input = input[end:]
		}
		if r, _ := utf8.DecodeRuneInString(input); input != "" && !unicode.IsSpace(r) {
			return nil, false
		}
		args = append(args, []byte(value.String()))
		input = strings.TrimSpace(input)
	}
	return args, true
}

// SQL PREPARE can reuse a deallocated name. Check the source and exact text
// on this connection immediately before Bind or Close.
const verifyPrepared = `SELECT 1 FROM pg_catalog.pg_prepared_statements
 WHERE NOT from_sql AND name COLLATE pg_catalog."C" OPERATOR(pg_catalog.=) $1
 AND statement COLLATE pg_catalog."C" OPERATOR(pg_catalog.=) $2`

func matchesPrepared(db *pgconn.PgConn, name, sql string) (bool, error) {
	result := db.ExecParams(context.Background(), verifyPrepared, [][]byte{[]byte(name), []byte(sql)}, nil, nil, nil)
	tag, err := result.Close()
	return tag.String() == "SELECT 1" && db.TxStatus() == 'T', err
}

func (s scanner) bindable() bool {
	switch s.first {
	case "ROLLBACK", "SAVEPOINT", "RELEASE":
		return false
	case "SET":
		return s.second != "TRANSACTION" && s.second != "SESSION"
	}
	return s.allowed()
}

// The SQL stays the same when the statement named by EXECUTE is replaced.
func (s scanner) preparable() bool {
	return s.bindable() && s.first != "EXECUTE" && !s.explainsExecute
}

type preparedStatements map[string]string

func (p preparedStatements) command(db *pgconn.PgConn, cmd, input, sql string, scan scanner) (*binding, error) {
	args, ok := bindArgs(input)
	if db.TxStatus() != 'T' || !ok {
		return nil, errBinding
	}
	name := ""
	if cmd != "\\bind" && len(args) > 0 {
		name = string(args[0])
		args = args[1:]
	}
	if len(args) > 65535 {
		return nil, errBinding
	}
	switch cmd {
	case "\\bind":
		if scan.bindable() {
			return &binding{sql: sql, params: args}, nil
		}
	case "\\parse":
		if scan.preparable() && name != "" && len(args) == 0 {
			_, err := db.Prepare(context.Background(), name, sql, nil)
			if err == nil && db.TxStatus() == 'T' {
				p[name] = sql
			}
			return nil, err
		}
	case "\\bind_named":
		if sql == "" && p[name] != "" {
			return &binding{name, p[name], args}, nil
		}
	case "\\close_prepared":
		if sql == "" && p[name] != "" && len(args) == 0 {
			valid, err := matchesPrepared(db, name, p[name])
			if err != nil {
				return nil, err
			}
			delete(p, name)
			if valid {
				return nil, db.Deallocate(context.Background(), name)
			}
		}
	}
	return nil, errBinding
}

var errBinding = errors.New("Refused. Check the transaction, query buffer, prepared statement and arguments.")
