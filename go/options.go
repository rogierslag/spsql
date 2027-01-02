package main

import (
	"errors"
	"fmt"
	"net/url"
	"os"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/spf13/pflag"
)

type action struct {
	value string
	file  bool
}

type outputOptions struct {
	pivot                         *crosstab
	file                          *os.File
	title                         string
	null                          *string
	customSeparator, noFooter     bool
	quiet, tuples, unaligned, raw bool
	noPassword                    bool
	separator, recordSeparator    string
	csv                           bool
	hideLimits, expanded, timing  bool
}

func (output *outputOptions) connectionArgs(args []string, actions *[]action, vars variables, scripts *scriptInput) (string, error) {
	flags := pflag.NewFlagSet("spsql-go", pflag.ContinueOnError)
	flags.SetOutput(os.Stderr)
	flags.Usage = func() {
		fmt.Fprintln(os.Stderr, "Usage: spsql-go [-v NAME=VALUE]... [-c SQL | -f FILE]... [-wqAt] [--csv] [-F SEP] [-R SEP] [-z0] [-h HOST] [-p PORT] [-U USER] [-d DBNAME] [DBNAME [USER]]")
	}
	assignments := flags.StringArrayP("set", "v", nil, "set a user variable")
	flags.FuncP("command", "c", "execute one SQL statement", func(value string) error {
		*actions = append(*actions, action{value: value})
		return nil
	})
	flags.FuncP("file", "f", "read a script (- for stdin)", func(value string) error {
		*actions = append(*actions, action{value: value, file: true})
		return nil
	})
	flags.StringP("host", "h", "", "host or socket directory")
	flags.StringP("port", "p", "", "server port")
	flags.StringP("username", "U", "", "database user")
	flags.StringP("dbname", "d", "", "database name or connection string")
	flags.BoolVarP(&output.noPassword, "no-password", "w", false, "never prompt for a password")
	flags.BoolVarP(&output.quiet, "quiet", "q", false, "suppress status messages")
	flags.BoolVarP(&output.tuples, "tuples-only", "t", false, "omit column names")
	flags.BoolFuncP("no-align", "A", "unaligned output", func(value string) error {
		enabled, err := strconv.ParseBool(value)
		output.unaligned, output.csv = enabled, false
		return err
	})
	flags.BoolFunc("csv", "CSV output", func(value string) error {
		enabled, err := strconv.ParseBool(value)
		output.unaligned, output.csv = enabled, enabled
		return err
	})
	flags.StringVarP(&output.recordSeparator, "record-separator", "R", "\n", "record separator")
	flags.BoolFuncP("record-separator-zero", "0", "NUL between records", func(string) error { output.recordSeparator = "\x00"; return nil })
	flags.BoolFuncP("field-separator-zero", "z", "NUL between fields", func(string) error { output.separator = "\x00"; return nil })
	flags.StringVarP(&output.separator, "field-separator", "F", "\t", "column separator")
	help := flags.Bool("help", false, "show help")
	if err := flags.Parse(args); err != nil {
		return "", errors.New("invalid arguments")
	}
	if *help {
		flags.Usage()
		return "", pflag.ErrHelp
	}
	for _, a := range *assignments {
		name, value, set := strings.Cut(a, "=")
		if name == "ON_ERROR_STOP" {
			scripts.stopOnError = false
			if set {
				enabled, err := boolean(value)
				if err != nil {
					return "", fmt.Errorf("ON_ERROR_STOP: %w", err)
				}
				scripts.stopOnError = enabled
			}
			continue
		}
		if !validName(name) || !utf8.ValidString(value) {
			return "", errVariable
		}
		if set {
			vars[name] = value
		} else {
			delete(vars, name)
		}
	}
	output.customSeparator = flags.Changed("field-separator") || flags.Changed("field-separator-zero")
	if output.unaligned && !output.customSeparator {
		output.separator = "|"
	}
	pos := flags.Args()
	var dsn string
	defaults := make(map[string]string)
	for _, param := range []struct{ name, key string }{{"host", "host"}, {"port", "port"}, {"dbname", "dbname"}, {"username", "user"}} {
		value, _ := flags.GetString(param.name)
		if !flags.Changed(param.name) {
			if (param.name != "dbname" && param.name != "username") || len(pos) == 0 {
				continue
			}
			value, pos = pos[0], pos[1:]
		}
		if value == "" {
			return "", fmt.Errorf("empty %s", param.name)
		}
		if param.name == "port" {
			n, e := strconv.ParseUint(value, 10, 16)
			if e != nil || n == 0 {
				return "", errors.New("invalid port")
			}
		}
		if param.name == "dbname" && isDSN(value) {
			dsn = value
			continue
		}
		defaults[param.key] = value
	}
	if len(pos) > 0 {
		return "", errors.New("unexpected positional argument")
	}
	return withDefaults(dsn, defaults), nil
}

// pgx resolves explicit settings before services, then environment variables.
// Keep flags explicit, but let the DSN override them.
func withDefaults(dsn string, defaults map[string]string) string {
	if len(defaults) == 0 {
		return dsn
	}
	if !strings.HasPrefix(dsn, "postgres://") && !strings.HasPrefix(dsn, "postgresql://") {
		var prefix strings.Builder
		escape := strings.NewReplacer(`\`, `\\`, `'`, `\'`)
		for key, value := range defaults {
			fmt.Fprintf(&prefix, "%s='%s' ", key, escape.Replace(value))
		}
		return prefix.String() + dsn
	}
	// A query parameter overrides the URI authority. Add only missing fields.
	base, query, _ := strings.Cut(dsn, "?")
	_, authority, _ := strings.Cut(base, "://")
	authority, _, _ = strings.Cut(authority, "/")
	if i := strings.LastIndexByte(authority, '@'); i >= 0 {
		if i > 0 && authority[0] != ':' {
			delete(defaults, "user")
		}
		authority = authority[i+1:]
	}
	if i := strings.LastIndexByte(authority, ':'); i > strings.LastIndexByte(authority, ']') {
		if i+1 < len(authority) {
			delete(defaults, "port")
		}
		authority = authority[:i]
	}
	if authority != "" {
		delete(defaults, "host")
	}
	var params []string
	for key, value := range defaults {
		params = append(params, key+"="+strings.ReplaceAll(url.QueryEscape(value), "+", "%20"))
	}
	if len(params) == 0 {
		return dsn
	}
	if query != "" {
		params = append(params, query)
	}
	return base + "?" + strings.Join(params, "&")
}

func isDSN(value string) bool {
	return strings.Contains(value, "=") || strings.HasPrefix(value, "postgresql://") || strings.HasPrefix(value, "postgres://")
}

// Keep the original settings across database-only switches. pgx resolves the
// last dbname before looking up credentials for the new database.
func switchDSN(base, target string) string {
	if isDSN(target) {
		return target
	}
	if strings.HasPrefix(base, "postgresql://") || strings.HasPrefix(base, "postgres://") {
		uri, query, _ := strings.Cut(base, "?")
		if query != "" {
			query += "&"
		}
		return uri + "?" + query + "dbname=" + strings.ReplaceAll(url.QueryEscape(target), "+", "%20")
	}
	return base + " " + withDefaults("", map[string]string{"dbname": target})
}

func connectCommand(line string) (string, bool) {
	fields := strings.Fields(line)
	if len(fields) == 0 || (fields[0] != "\\c" && fields[0] != "\\connect") {
		return "", false
	}
	return strings.TrimSpace(strings.TrimSpace(line)[len(fields[0]):]), true
}
