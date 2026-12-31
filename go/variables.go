package main

import (
	"context"
	_ "embed"
	"errors"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/jackc/pgx/v5/pgconn"
)

type variables map[string]string

var errVariable = errors.New("invalid or reserved variable name or arguments")
var errSubstitution = errors.New("expected a defined, quoted variable")

//go:embed reserved.txt
var reserved string

var reservedNames = func() map[string]bool {
	names := make(map[string]bool)
	for _, name := range strings.Fields(reserved) {
		names[name] = true
	}
	return names
}()

func validPrefix(name string) bool {
	for i := 0; i < len(name); i++ {
		if name[i] >= 128 || !ident(name[i]) {
			return false
		}
	}
	return true
}

func validName(name string) bool {
	return name != "" && validPrefix(name) && !reservedNames[strings.ToUpper(name)]
}

func (v variables) command(cmd, arg string, read func(string) (string, error)) error {
	args, ok := bindArgs(arg)
	if !ok || len(args) < 1 || len(args) > 2 {
		return errVariable
	}
	name := string(args[0])
	if cmd == "\\prompt" {
		name = string(args[len(args)-1])
	}
	if !validName(name) {
		return errVariable
	}
	switch cmd {
	case "\\unset":
		if len(args) != 1 {
			return errVariable
		}
		delete(v, name)
	case "\\set":
		value := ""
		if len(args) == 2 {
			value = string(args[1])
		}
		v[name] = value
	case "\\prompt":
		if read == nil {
			return errors.New("prompt requires interactive input")
		}
		prompt := name + ": "
		if len(args) == 2 {
			prompt = strings.Map(func(r rune) rune {
				if unicode.IsControl(r) {
					return -1
				}
				return r
			}, string(args[0]))
		}
		value, err := read(prompt)
		if err != nil || !utf8.ValidString(value) || strings.ContainsRune(value, 0) {
			return errors.New("prompt cancelled")
		}
		v[name] = value
	}
	return nil
}

// Scan only the original input for commands. Check the expanded SQL separately.
func (v variables) expand(line string, offsets []int) (string, error) {
	var out strings.Builder
	start := 0
	for _, i := range offsets {
		q := line[i+1]
		if q != '\'' && q != '"' {
			return "", errSubstitution
		}
		n := strings.IndexByte(line[i+2:], q)
		if n < 0 {
			return "", errSubstitution
		}
		value, ok := v[line[i+2:i+2+n]]
		if !ok {
			return "", errSubstitution
		}
		out.WriteString(line[start:i])
		if q == '\'' {
			out.WriteString(" E'" + strings.NewReplacer("\\", "\\\\", "'", "''").Replace(value) + "' ")
		} else {
			out.WriteString(" \"" + strings.ReplaceAll(value, "\"", "\"\"") + "\" ")
		}
		start = i + n + 3
	}
	out.WriteString(line[start:])
	return out.String(), nil
}

func (v variables) capture(db *pgconn.PgConn, sql, prefix string) (string, error) {
	result := db.ExecParams(context.Background(), sql, nil, nil, nil, nil)
	fields := result.FieldDescriptions()
	var values []*string
	rows := 0
	for result.NextRow() {
		rows++
		if rows == 1 {
			values = make([]*string, len(result.Values()))
			for i, b := range result.Values() {
				if b != nil {
					text := string(b)
					values[i] = &text
				}
			}
		}
	}
	tag, err := result.Close()
	if err != nil {
		return "", err
	}
	if rows != 1 || len(fields) != len(values) {
		return tag.String(), errors.New("gset requires exactly one row")
	}
	updates := make(map[string]*string)
	for i, f := range fields {
		name := prefix + f.Name
		if _, dup := updates[name]; dup || !validName(name) {
			return tag.String(), errVariable
		}
		updates[name] = values[i]
	}
	for name, value := range updates {
		if value == nil {
			delete(v, name)
		} else {
			v[name] = *value
		}
	}
	return tag.String(), nil
}
