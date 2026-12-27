package main

import (
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"

	"github.com/spf13/pflag"
)

type outputOptions struct {
	quiet, tuples, unaligned, raw bool
	separator                     string
	hideLimits                    bool
}

// Set CLI defaults before pgx resolves the DSN. This keeps explicit DSN
// settings ahead of flags and environment variables, including TLS settings.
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
	if output.unaligned && !flags.Changed("field-separator") {
		output.separator = "|"
	}
	pos := flags.Args()
	var dsn string
	for _, param := range []struct{ name, key string }{{"host", "PGHOST"}, {"port", "PGPORT"}, {"dbname", "PGDATABASE"}, {"username", "PGUSER"}} {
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
		if err := os.Setenv(param.key, value); err != nil {
			return "", err
		}
	}
	if len(pos) > 0 {
		return "", errors.New("unexpected positional argument")
	}
	return dsn, nil
}
