package main

import (
	"errors"
	"fmt"
	"net/url"
	"os"
	"strconv"
	"strings"

	"github.com/spf13/pflag"
)

type outputOptions struct {
	title                         string
	null                          *string
	customSeparator, noFooter     bool
	quiet, tuples, unaligned, raw bool
	separator                     string
	hideLimits, expanded, timing  bool
}

func (output *outputOptions) connectionArgs(args []string, commands *[]string) (string, error) {
	flags := pflag.NewFlagSet("spsql-go", pflag.ContinueOnError)
	flags.SetOutput(os.Stderr)
	flags.Usage = func() {
		fmt.Fprintln(os.Stderr, "Usage: spsql-go [-c SQL]... [-qAt] [-F SEP] [-h HOST] [-p PORT] [-U USER] [-d DBNAME] [DBNAME [USER]]")
	}
	flags.StringArrayVarP(commands, "command", "c", nil, "execute one SQL statement (repeatable)")
	flags.StringP("host", "h", "", "host or socket directory")
	flags.StringP("port", "p", "", "server port")
	flags.StringP("username", "U", "", "database user")
	flags.StringP("dbname", "d", "", "database name or connection string")
	flags.BoolVarP(&output.quiet, "quiet", "q", false, "suppress status messages")
	flags.BoolVarP(&output.tuples, "tuples-only", "t", false, "omit column names")
	flags.BoolVarP(&output.unaligned, "no-align", "A", false, "unaligned output")
	flags.StringVarP(&output.separator, "field-separator", "F", "\t", "column separator")
	help := flags.Bool("help", false, "show help")
	if err := flags.Parse(args); err != nil {
		return "", errors.New("invalid arguments")
	}
	if *help {
		flags.Usage()
		return "", pflag.ErrHelp
	}
	if os.Getenv("PGHOSTADDR") != "" {
		return "", errors.New("PGHOSTADDR is unsupported. Specify PGHOST explicitly")
	}
	output.customSeparator = flags.Changed("field-separator")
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
		if param.name == "dbname" && (strings.Contains(value, "=") || strings.HasPrefix(value, "postgresql://") || strings.HasPrefix(value, "postgres://")) {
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
