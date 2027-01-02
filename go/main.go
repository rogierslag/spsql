package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/chzyer/readline"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/spf13/pflag"
)

const transactionLimits = `SELECT pg_catalog.set_config(name,
       least(nullif(setting::int, 0), cap_ms)::text, true) AS effective_timeout,
       name
FROM pg_catalog.pg_settings
JOIN (VALUES ('lock_timeout', 5000),
             ('statement_timeout', 60000),
             ('idle_in_transaction_session_timeout', 300000)) AS limits(name, cap_ms)
USING (name)`

var errScriptStopped = errors.New("script stopped by ON_ERROR_STOP")

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		var connectionError *pgconn.ConnectionError
		switch {
		case errors.Is(err, errScriptStopped):
			os.Exit(3)
		case errors.As(err, &connectionError):
			os.Exit(2)
		default:
			os.Exit(1)
		}
	}
}

func run() error {
	var output outputOptions
	defer func() {
		if output.file != nil {
			output.file.Close()
		}
	}()
	var scripts scriptInput
	var actions []action
	vars := make(variables)
	dsn, err := output.connectionArgs(os.Args[1:], &actions, vars, &scripts)
	if errors.Is(err, pflag.ErrHelp) {
		return nil
	}
	if err != nil {
		return err
	}
	if err := os.Setenv("PGAPPNAME", "spsql-go"); err != nil {
		return err
	}
	// Connect2 checks password file permissions before reading credentials.
	ctx := context.Background()
	db, err := pgconn.Connect2(ctx, dsn, pgconn.ConnectOptions2{})
	if err != nil {
		var connectionError *pgconn.ConnectionError
		if !errors.As(err, &connectionError) || connectionError.Phase == "input" {
			return errors.New("invalid connection settings")
		}
		return err
	}
	defer func() { db.Close(ctx) }()
	var read, readValue func(string) (string, error)
	batch := len(actions) > 0
	stdinSQL := !batch
	for _, a := range actions {
		if a.file && a.value == "-" {
			stdinSQL = true
		}
	}
	readingStdin := !batch
	terminalInput := readline.IsTerminal(int(os.Stdin.Fd()))
	interactive := terminalInput && !batch
	output.hideLimits = batch || output.quiet || (output.unaligned && !interactive)
	output.raw = output.unaligned && !readline.IsTerminal(int(os.Stdout.Fd()))
	// readline has no iterator. Mirror only entries saved to the editor.
	const historyLimit = 100
	var history []string
	var tabs tabEditor
	if terminalInput && (interactive || !stdinSQL) {
		tabs.input = readline.NewCancelableStdin(os.Stdin)
		defer tabs.input.Close()
		terminal, err := readline.NewEx(&readline.Config{
			Stdin: tabs.input, Listener: &tabs, AutoComplete: &tabs,
			DisableAutoSaveHistory: true, HistoryLimit: historyLimit,
		})
		if err != nil {
			return err
		}
		defer terminal.Close()
		tabs.terminal = terminal
		readValue = func(prompt string) (string, error) {
			terminal.SetPrompt(prompt)
			return terminal.Readline()
		}
		read = func(prompt string) (string, error) {
			line, e := readValue(prompt)
			if e == nil && strings.HasSuffix(prompt, "> ") && line != "" {
				if _, connect := connectCommand(line); connect {
					// Discard the editor's temporary copy too.
					terminal.SaveHistory("")
				} else {
					terminal.SaveHistory(line)
					if len(history) == 0 || history[len(history)-1] != line {
						history = append(history, line)
						if len(history) > historyLimit {
							history = history[1:]
						}
					}
				}
			}
			return line, e
		}
	} else {
		reader := bufio.NewReader(os.Stdin)
		read = func(prompt string) (string, error) {
			if !output.quiet && !batch {
				fmt.Fprint(os.Stderr, prompt)
			}
			line, e := reader.ReadString('\n')
			if e == io.EOF && line != "" {
				e = nil
			}
			return line, e
		}
	}
	environment := os.Getenv("SPSQL_ENV")
	if environment == "" {
		environment = "UNLABELLED"
	}
	connectionLabel := func() string {
		info := db.ConnectionInfo()
		return safe(fmt.Sprintf("[%s] %s@%s/%s", environment, info.User, db.Conn().RemoteAddr(), info.Database))
	}
	label := connectionLabel()
	if !output.quiet && !batch {
		fmt.Fprintln(os.Stderr, "Use BEGIN; to start, end SQL statements with ; and quit with \\q.")
	}
	var pending strings.Builder
	var scan scanner
	var bound *binding
	prepared := make(preparedStatements)
	defer func() {
		for len(scripts.files) > 0 {
			scripts.pop()
		}
	}()
	failed, hadFailure := false, false
	commandMode := false
	finish := func() error {
		if err := scripts.finish(); err != nil {
			return err
		}
		if !interactive && db.TxStatus() != 'I' {
			return errors.New("uncommitted transaction at end of input, disconnecting")
		}
		if !interactive && (hadFailure || scan.first != "" || scan.open()) {
			return errors.New("input failed or incomplete")
		}
		return nil
	}
	var tags []string
	lastError := "No previous error."
	var omitted int
	handleError := func(err error) error {
		if err != nil {
			var pgErr *pgconn.PgError
			if db.IsClosed() || !errors.As(err, &pgErr) {
				return fmt.Errorf("session stopped, verify any pending commit: %w", err)
			}
			failed = true
			lastError = safe(pgErr.Error())
			for _, f := range []struct{ key, value string }{{"DETAIL", pgErr.Detail}, {"HINT", pgErr.Hint}, {"CONTEXT", pgErr.Where}, {"ROUTINE", pgErr.Routine}} {
				if f.value != "" {
					lastError += "\n" + f.key + ": " + safe(f.value)
				}
			}
			fmt.Fprintln(os.Stderr, safe(err.Error()))
		}
		return nil
	}
	record := func(tag string) {
		if len(tags) == 20 {
			tags = tags[1:]
			omitted++
		}
		tags = append(tags, safe(tag))
	}
	type requestMode int
	const (
		executeRequest requestMode = iota
		describeRequest
		passwordRequest
	)
	exec := func(name, sql string, params [][]byte, output outputOptions, mode requestMode) error {
		describe := mode == describeRequest
		var tag string
		start := time.Now()
		var err error
		if describe {
			err = describeQuery(db, sql, output)
		} else {
			err = execute(db, name, sql, params, output, &tag)
		}
		if output.timing && sql != transactionLimits {
			fmt.Printf("Time: %.3f ms\n", time.Since(start).Seconds()*1000)
		}
		if db.TxStatus() == 'I' {
			tags, omitted = nil, 0
		} else if !describe && err == nil && tag != "BEGIN" && sql != transactionLimits {
			record(tag)
		}
		if mode == passwordRequest && err != nil {
			// Server details may contain the entire ALTER ROLE statement.
			var pgErr *pgconn.PgError
			if db.IsClosed() || !errors.As(err, &pgErr) {
				return errors.New("session stopped during password change")
			}
			failed = true
			lastError = "Password change failed."
			fmt.Fprintln(os.Stderr, lastError)
			return nil
		}
		if err == nil && output.pivot != nil && output.pivot.problem != "" {
			failed = true
			fmt.Fprintln(os.Stderr, "Refused.", output.pivot.problem)
		}
		return handleError(err)
	}
	for {
		if db.ParameterStatus("standard_conforming_strings") != "on" || db.ParameterStatus("client_encoding") != "UTF8" {
			return errors.New("requires UTF8 and standard_conforming_strings=on")
		}
		state := map[byte]string{'I': "LOCKED", 'T': "TX", 'E': "FAILED"}[db.TxStatus()]
		if db.IsClosed() || state == "" {
			return errors.New("connection unavailable")
		}
		included := len(scripts.files) > 0 && !(scripts.topFile && len(scripts.files) == 1)
		if failed {
			if scripts.stopOnError && !interactive {
				if commandMode {
					return errors.New("command stopped by ON_ERROR_STOP")
				}
				return errScriptStopped
			}
			if included {
				return errors.New("included script failed")
			}
			hadFailure, failed = true, false
		}
		commandMode = false
		var line string
		if len(scripts.files) > 0 {
			var e error
			line, e = scripts.read()
			if e == io.EOF {
				if err := scripts.finish(); err != nil {
					return err
				}
				if pending.Len() != 0 || bound != nil {
					return errors.New("incomplete script")
				}
				scripts.pop()
				if !included {
					scripts.topFile = false
				}
				continue
			}
			if e != nil {
				return e
			}
		} else if !readingStdin {
			if len(actions) == 0 {
				return finish()
			}
			a := actions[0]
			actions = actions[1:]
			if a.file {
				if a.value == "-" {
					readingStdin = true
				} else {
					if err := scripts.push(a.value); err != nil {
						return err
					}
					scripts.topFile = true
				}
				continue
			}
			commandMode = true
			line = a.value
		} else {
			var e error
			prompt := fmt.Sprintf("%s [%s]> ", label, state)
			if pending.Len() != 0 || bound != nil {
				prompt = "... "
			}
			if interactive && scripts.active() && scripts.key == "" {
				tabs.complete = func(left, right string) (string, []string, error) {
					c := completionAt(pending.String(), left, right, state, bound != nil)
					words, err := c.candidates(db)
					if fatal := handleError(err); fatal != nil {
						return "", nil, fatal
					}
					if db.IsClosed() || state == "TX" && db.TxStatus() != 'T' && (err == nil || db.TxStatus() != 'E') {
						return "", nil, errors.New("connection unavailable after completion")
					}
					if err != nil {
						if db.TxStatus() == 'E' {
							state = "FAILED"
						}
						tabs.terminal.SetPrompt(fmt.Sprintf("%s [%s]> ", label, state))
						fmt.Fprintf(tabs.terminal.Stderr(), "Completion failed [%s]\n", state)
					}
					return c.prefix, words, nil
				}
			}
			line, e = read(prompt)
			tabs.complete = nil
			if tabs.fatal != nil {
				return tabs.fatal
			}
			if errors.Is(e, readline.ErrInterrupt) {
				bound = nil
				pending.Reset()
				scan = scanner{}
				continue
			}
			if e == io.EOF {
				if batch {
					if err := scripts.finish(); err != nil {
						return err
					}
					if pending.Len() != 0 || bound != nil {
						return errors.New("incomplete stdin script")
					}
					readingStdin = false
					continue
				}
				return finish()
			}
			if e != nil {
				return e
			}
		}
		line = strings.TrimSuffix(line, "\n") + "\n"
		if !utf8.ValidString(line) || strings.IndexByte(line, 0) >= 0 {
			return errors.New("invalid SQL input")
		}
		var sql string
		var params [][]byte
		var current scanner
		s := strings.TrimSpace(line)
		meta := !commandMode && !scan.open() && strings.HasPrefix(s, "\\")
		if !commandMode && !scripts.active() {
			if scripts.skipped.open() || !meta {
				scripts.skipped.feed(line)
				continue
			}
			scripts.skipped = scanner{}
		}
		if meta {
			cmd := strings.Fields(s)[0]
			arg := strings.TrimSpace(s[len(cmd):])
			if scripts.key != "" {
				if cmd == "\\unrestrict" && arg == scripts.key {
					scripts.key = ""
				} else {
					failed = true
					fmt.Fprintln(os.Stderr, "Refused. Restricted mode.")
				}
				continue
			}
			if handled, err := scripts.control(cmd, arg, vars, pending.Len() != 0 || bound != nil); handled {
				if err != nil {
					return err
				}
				continue
			}
			if !scripts.active() {
				continue
			}
			if included || batch {
				switch cmd {
				case "\\c", "\\connect", "\\prompt", "\\password", "\\quit", "\\q":
					return errors.New("command unavailable in script files")
				}
			}
		}
		if bound != nil {
			b := bound
			bound = nil
			if s == "\\g" || s == "\\gx" {
				if state != "TX" {
					failed = true
					fmt.Fprintln(os.Stderr, "Refused. Binding requires an active transaction.")
					continue
				}
				if b.name != "" {
					ok, err := matchesPrepared(db, b.name, b.sql)
					if err != nil {
						if err := handleError(err); err != nil {
							return err
						}
						continue
					}
					if !ok {
						delete(prepared, b.name)
						failed = true
						fmt.Fprintln(os.Stderr, "Refused. Stale prepared statement.")
						continue
					}
				}
				format := output
				format.expanded = format.expanded || s == "\\gx"
				if err := exec(b.name, b.sql, b.params, format, executeRequest); err != nil {
					return err
				}
				continue
			}
			if (!interactive || included) && meta && strings.Fields(s)[0] == "\\gset" {
				return errors.New("gset cannot execute a binding")
			}
			if _, connect := connectCommand(s); !connect && s != "\\r" && s != "\\reset" {
				failed = true
				fmt.Fprintln(os.Stderr, "Refused. Expected \\g or \\gx after binding.")
				continue
			}
		}
		if meta {
			cmd := strings.Fields(s)[0]
			arg := strings.TrimSpace(s[len(cmd):])
			if query := monitorQuery(cmd); query != "" {
				switch {
				case state == "TX" && arg == "":
					if err := exec("", query, nil, output, executeRequest); err != nil {
						return err
					}
				case state == "LOCKED" && arg == "":
					if err := handleError(monitorOnce(db, query, output)); err != nil {
						return err
					}
				case state == "LOCKED" && strings.Fields(arg)[0] == `\watch`:
					w, ok := parseWatch(arg)
					if !ok {
						failed = true
						fmt.Fprintln(os.Stderr, `Refused. Invalid \watch options.`)
					} else if err := handleError(watch(db, query, output, w)); err != nil {
						return err
					}
				default:
					failed = true
					fmt.Fprintln(os.Stderr, `Refused. Use a monitor on its own or append \watch while LOCKED.`)
				}
				continue
			}
			switch cmd {
			case "\\password":
				if !interactive {
					return errors.New("password requires an interactive terminal")
				}
				if state != "TX" || pending.Len() != 0 {
					fmt.Fprintln(os.Stderr, "Refused. Password changes require an active transaction and an empty buffer.")
					continue
				}
				sql, err := passwordSQL(db, arg)
				if err != nil {
					if fatal := handleError(err); fatal != nil {
						return fatal
					}
					continue
				}
				if sql == "" {
					continue
				}
				var check scanner
				check.feed(sql)
				if db.TxStatus() != 'T' || !check.allowed() || check.open() {
					return errors.New("invalid password request")
				}
				if err := exec("", sql, nil, output, passwordRequest); err != nil {
					return err
				}
				continue
			case "\\set", "\\unset", "\\prompt":
				err := vars.command(cmd, arg, readValue)
				if err != nil {
					if !interactive || included {
						return err
					}
					fmt.Fprintln(os.Stderr, "Refused.", err)
				}
				continue
			case "\\o", "\\out", "\\w", "\\write":
				if err := output.fileCommand(cmd, arg, pending.String()); err != nil {
					failed = true
					fmt.Fprintln(os.Stderr, "Refused.", err)
				}
				continue
			case "\\copy":
				if state != "TX" {
					failed = true
					fmt.Fprintln(os.Stderr, "Refused. COPY requires an active transaction.")
					continue
				}
				t, err := parseCopy(arg)
				if err != nil {
					failed = true
					fmt.Fprintln(os.Stderr, "Refused.", err)
					continue
				}
				tag, local, err := t.run(db)
				if local != nil {
					failed = true
					fmt.Fprintln(os.Stderr, local)
				}
				if err := handleError(err); err != nil {
					return err
				}
				if tag != "" {
					record(tag)
				}
				continue
			case "\\bind", "\\parse", "\\bind_named", "\\close_prepared":
				var err error
				bound, err = prepared.command(db, cmd, arg, pending.String(), scan)
				pending.Reset()
				scan = scanner{}
				if errors.Is(err, errBinding) {
					failed = true
					fmt.Fprintln(os.Stderr, err)
				} else if err := handleError(err); err != nil {
					return err
				}
				continue
			}
		}
		var catalog *catalogRequest
		if meta {
			catalog = catalogQuery(s)
		}
		if meta && catalog == nil && strings.Fields(s)[0] != "\\gset" && !(state == "LOCKED" && strings.Fields(s)[0] == `\watch`) && s != "\\g" && s != "\\gx" && s != "\\gdesc" && s != "\\crosstabview" {
			if target, connect := connectCommand(s); connect {
				var problem string
				switch {
				case state != "LOCKED" || pending.Len() != 0:
					problem = "Switching requires LOCKED and an empty query buffer."
				case target == "" || target == "-" || strings.ContainsAny(target, "`|\r\n"):
					problem = "Specify a database name or connection string."
				default:
					next, err := pgconn.Connect2(ctx, switchDSN(dsn, target), pgconn.ConnectOptions2{})
					if err == nil && next.TxStatus() == 'I' && next.ParameterStatus("standard_conforming_strings") == "on" && next.ParameterStatus("client_encoding") == "UTF8" {
						db.Close(ctx)
						db = next
						clear(prepared)
						if isDSN(target) {
							dsn = target
						}
						label = connectionLabel()
						lastError = "No previous error."
						if !output.quiet {
							fmt.Println(label, "[LOCKED]")
						}
						continue
					}
					if next != nil {
						next.Close(ctx)
					}
					problem = "Could not connect to the requested database."
				}
				if !interactive || included {
					return errors.New(problem)
				}
				fmt.Fprintln(os.Stderr, problem, "Connection unchanged.")
				continue
			}
			args := strings.Fields(s)
			switch s {
			case "\\s":
				for _, entry := range history {
					fmt.Println(escapeControls(entry))
				}
			case "\\q", "\\quit":
				return finish()
			case "\\r", "\\reset":
				pending.Reset()
				scan = scanner{}
			case "\\p", "\\print":
				if pending.Len() == 0 {
					fmt.Println("Query buffer is empty.")
				} else {
					for _, part := range strings.Split(strings.TrimSuffix(pending.String(), "\n"), "\n") {
						fmt.Println(safe(part))
					}
				}
			case "\\?":
				fmt.Println(`\?  Show commands
\copy table TO STDOUT  Export rows in a transaction
\copy table TO file | FROM file  Transfer local files, optionally with CSV HEADER
\o or \out [file]  Redirect query results or restore stdout
\w or \write file  Save unfinished SQL
\i or \include file  Run a file from the working directory
\ir or \include_relative file  Resolve relative to the including file
\if boolean | \elif boolean | \else | \endif  Select a branch
\restrict key | \unrestrict key  Disable or restore backslash commands
\set name [value] | \unset name  Set or remove a user variable
\prompt [message] name  Read a variable interactively
\activity  Running queries, duration and waits
\locks  Blocked sessions and their blockers
\progress  Maintenance, COPY and backup progress
\transactions  Open transactions, oldest first
\replication  WAL senders and replication lag
\connections  Client connections by database, role and application
\sizes  20 largest user tables and indexes
\vacuum  Dead rows and recent vacuum and analyze times
Append \watch [options] to any monitor while LOCKED
\watch [seconds] [count=N] [min_rows=N]  Repeat a read-only query while LOCKED
\gset [prefix]  Store one result row in variables
\g  Execute the query buffer
\encoding [UTF8]  Show or confirm UTF8
\s  Show interactive session history
\crosstabview  Pivot the query buffer by row, column and value
\gx  Execute the query buffer with expanded output once
\bind [value ...]  Bind text values to the current query, then use \g or \gx
\parse name  Prepare the current query without running it
\bind_named name [value ...]  Bind a prepared statement, then use \g or \gx
\close_prepared name  Close a prepared statement
\gdesc  Describe result columns without executing the query
Append S for system objects, + for details, x for one expanded result
\d [pattern]  List relations or describe matches
\dt \di \dv \dm \ds \dE  Tables, indexes, views, materialized views, sequences, foreign tables
\dn \du \l (\list) \df \dx  Schemas, roles, databases, functions, extensions
\dp (\z)  Privileges
\db \dg \drg \drds \ddp \dconfig \dd  Tablespaces, roles, settings and comments
\sv \sf  View and routine definitions
\df[a|n|p|t|w] \da  Filter routines or list aggregates
\dT \dD \do \dC \dc \dO \dL  Types, domains, operators, casts, conversions, collations, languages
\dP[itn] \dX  Partitioned relations and extended statistics
\dy \dRp \dRs  Event triggers, publications and subscriptions
\des \det \deu \dew  Foreign servers, tables, user mappings and wrappers
\dF \dFd \dFp \dFt  Text search configurations, dictionaries, parsers and templates
\dA \dAc \dAf \dAo \dAp  Access methods, classes, families, operators and support functions
\dl (\lo_list)  Large objects
\h (\help) [topic]  SQL syntax     \copyright  PostgreSQL license
\a \t \f \C \pset  Output format, tuples, separator, title and settings
\echo \qecho \warn  Print messages
\c or \connect database  Switch while LOCKED with an empty buffer
\password [role]  Change a password in an interactive transaction
\conninfo  Show the connection
\p or \print  Show unfinished SQL
\r or \reset  Clear unfinished SQL
\x [on|off]  Toggle expanded output
\timing [on|off]  Toggle query timing
\errverbose  Show the last server error
\q or \quit  Disconnect`)
			case "\\conninfo":
				fmt.Println(label)
			case "\\errverbose":
				fmt.Fprintln(os.Stderr, lastError)
			default:
				if output.local(args[0], strings.TrimSpace(s[len(args[0]):])) {
					continue
				}
				if (args[0] == "\\x" || args[0] == "\\timing") && (len(args) == 1 || len(args) == 2 && (args[1] == "on" || args[1] == "off")) {
					setting, name := &output.expanded, "Expanded display"
					if args[0] == "\\timing" {
						setting, name = &output.timing, "Timing"
					}
					*setting = len(args) == 1 && !*setting || len(args) == 2 && args[1] == "on"
					if !output.quiet {
						fmt.Printf("%s is %s.\n", name, map[bool]string{true: "on", false: "off"}[*setting])
					}
				} else {
					failed = true
					fmt.Fprintln(os.Stderr, "Refused.", refusal(s))
				}
			}
			continue
		}
		var capture, pivot bool
		var watching string
		var prefix string
		describe := false
		format := output
		if catalog != nil {
			sql, params = catalog.sql, catalog.params
			format.expanded = format.expanded || catalog.expanded
			// Leave unfinished input alone and use the normal SQL guard below.
			current.feed(sql)
		} else {
			var refs []int
			before := scan
			complete, end := scan.scanLine(line, !commandMode, &refs)
			if end < len(line) && scripts.key != "" {
				failed = true
				fmt.Fprintln(os.Stderr, "Refused. Restricted mode.")
				pending.Reset()
				scan = scanner{}
				continue
			}
			part := line[:end]
			if len(refs) > 0 {
				expanded, err := vars.expand(part, refs)
				if err != nil {
					if !interactive || included {
						return err
					}
					fmt.Fprintln(os.Stderr, "Refused.", err)
					pending.Reset()
					scan = scanner{}
					continue
				}
				part = expanded
				scan = before
				complete = scan.feed(part) || end < len(line)
			}
			pending.WriteString(part)
			if end < len(line) {
				suffix := strings.TrimSpace(line[end:])
				if _, connect := connectCommand(suffix); connect && !interactive {
					return errors.New("Refused. Database switches must be on a separate line.")
				}
				if strings.Fields(suffix)[0] == `\watch` {
					watching = suffix
				} else if strings.Fields(suffix)[0] == "\\gset" {
					capture = true
					prefix = strings.TrimSpace(suffix[len("\\gset"):])
				} else {
					switch suffix {
					case "\\g":
					case "\\crosstabview":
						pivot = true
					case "\\gx":
						format.expanded = true
					case "\\gdesc":
						describe = true
					default:
						failed = true
						fmt.Fprintln(os.Stderr, "Refused.", refusal(suffix))
						pending.Reset()
						scan = scanner{}
						continue
					}
				}
				if !capture && scan.first == "" {
					failed = true
					fmt.Fprintln(os.Stderr, "Query buffer is empty.")
					pending.Reset()
					scan = scanner{}
					continue
				}
			}
			if commandMode && (scan.open() || scan.first == "") {
				return errors.New("empty or incomplete SQL command")
			}
			if !commandMode && !complete {
				if scan.first == "" && !scan.open() {
					pending.Reset()
				}
				continue
			}
			sql = pending.String()
			current = scan
			pending.Reset()
			scan = scanner{}
		}
		if watching != "" {
			w, ok := parseWatch(watching)
			if state != "LOCKED" || !current.watchable() || !ok {
				failed = true
				fmt.Fprintln(os.Stderr, `Refused. \watch requires LOCKED, a read-only query and valid options.`)
			} else if fatal := handleError(watch(db, sql, output, w)); fatal != nil {
				return fatal
			}
			continue
		}
		if capture {
			var problem error
			if state != "TX" || !current.bindable() || !validPrefix(prefix) {
				problem = errors.New("gset requires a query in a transaction and an optional prefix")
			} else {
				start := time.Now()
				tag, err := vars.capture(db, sql, prefix)
				if output.timing {
					fmt.Printf("Time: %.3f ms\n", time.Since(start).Seconds()*1000)
				}
				if tag != "" {
					record(tag)
					problem = err
				} else if err != nil {
					if fatal := handleError(err); fatal != nil {
						return fatal
					}
					problem = errors.New("gset query failed")
				}
			}
			if problem != nil {
				if !interactive || included {
					return problem
				}
				fmt.Fprintln(os.Stderr, "Refused.", problem)
			}
			continue
		}
		command := current.command()
		switch {
		case state != "FAILED" && !describe && current.setsIsolation:
			failed = true
			fmt.Fprintln(os.Stderr, "Refused. spsql runs a timeout query immediately after BEGIN. Set isolation when starting a new transaction, for example BEGIN ISOLATION LEVEL SERIALIZABLE;")
			continue
		case state == "LOCKED":
			sql = current.begin()
			if describe || sql == "" {
				failed = true
				fmt.Fprintln(os.Stderr, "Refused. Use BEGIN; first.")
				continue
			}
		case !describe && command == "ROLLBACK":
			sql = "ROLLBACK"
		case state == "FAILED":
			failed = true
			fmt.Fprintln(os.Stderr, "Refused. Use ROLLBACK; first.")
			continue
		case !describe && command == "COMMIT":
			if included || scripts.scripted && !interactive && !commandMode {
				failed = true
				fmt.Fprintln(os.Stderr, "Refused. Cannot confirm a script commit.")
				continue
			}
			// Command tags contain counts without retaining SQL or literal values.
			var review strings.Builder
			fmt.Fprintf(&review, "Commit on %s\nExecuted statements (including any rolled back to savepoints)\n", label)
			if omitted > 0 {
				fmt.Fprintf(&review, "  %d earlier statements omitted\n", omitted)
			}
			for _, tag := range tags {
				fmt.Fprintf(&review, "  %s\n", tag)
			}
			if _, err := fmt.Fprint(os.Stderr, review.String()); err != nil {
				return err
			}
			var token [4]byte
			if _, err := rand.Read(token[:]); err != nil {
				return err
			}
			code := fmt.Sprintf("%x", token)
			// Let the editor display the input prompt after entering raw mode.
			prompt := ""
			challenge := "Type " + code + " to commit: "
			confirm := read
			var tty *os.File
			if stdinSQL && !interactive {
				// A terminal supplying SQL cannot also supply confirmation.
				if !terminalInput {
					tty, _ = os.Open("/dev/tty")
				}
				if tty == nil {
					failed = true
					fmt.Fprintln(os.Stderr, "Commit cancelled. No separate terminal available.")
					continue
				}
				confirm = func(string) (string, error) { return bufio.NewReader(tty).ReadString('\n') }
			} else if terminalInput {
				challenge = "Commit code: " + code + "\n"
				prompt = "Type the code to commit: "
			}
			if _, err := fmt.Fprint(os.Stderr, challenge); err != nil {
				if tty != nil {
					tty.Close()
				}
				return err
			}
			answer, e := confirm(prompt)
			if tty != nil {
				tty.Close()
			}
			if e != nil || strings.TrimSpace(answer) != code {
				failed = true
				fmt.Fprintln(os.Stderr, "Commit cancelled.")
				continue
			}
			sql = "COMMIT"
		default:
			if !current.allowed() {
				failed = true
				fmt.Fprintln(os.Stderr, "Refused. Unsupported statement.")
				continue
			}
			if pivot {
				format.pivot = &crosstab{}
				format.expanded = false
			}
		}
		mode := executeRequest
		if describe {
			mode = describeRequest
		}
		if err := exec("", sql, params, format, mode); err != nil {
			return err
		}
		if state == "LOCKED" && db.TxStatus() == 'T' {
			if err := exec("", transactionLimits, nil, output, executeRequest); err != nil {
				return err
			}
		}
	}
}

func escapeControls(text string) string {
	var escaped strings.Builder
	for _, c := range text {
		if unicode.IsControl(c) {
			escaped.WriteString(safe(string(c)))
		} else {
			escaped.WriteRune(c)
		}
	}
	return escaped.String()
}

func safe(s string) string {
	q := strconv.Quote(s)
	return q[1 : len(q)-1]
}

// Keep tabs and newlines escaped in our streaming format. Use psql's
// uppercase hex escapes for the remaining controls except carriage return.
func alignedField(text string) string {
	var out strings.Builder
	start := 0
	for i, c := range text {
		if !unicode.IsControl(c) || c == '\t' || c == '\n' || c == '\r' {
			continue
		}
		out.WriteString(safe(text[start:i]))
		if c < 128 {
			fmt.Fprintf(&out, "\\x%02X", c)
		} else {
			fmt.Fprintf(&out, "\\u%04X", c)
		}
		start = i + utf8.RuneLen(c)
	}
	if start == 0 {
		return safe(text)
	}
	out.WriteString(safe(text[start:]))
	return out.String()
}

func execute(db *pgconn.PgConn, name, sql string, params [][]byte, output outputOptions, commandTag *string) error {
	// ExecParams enforces a single statement even with zero parameters.
	var result *pgconn.ResultReader
	if name != "" {
		result = db.ExecPrepared(context.Background(), name, params, nil, nil)
	} else {
		result = db.ExecParams(context.Background(), sql, params, nil, nil, nil)
	}
	hidden := sql == transactionLimits && output.hideLimits
	out := bufio.NewWriter(output.writer())
	csv := output.csv && !output.expanded
	separator, record, end := output.separator, output.recordSeparator, "\n"
	if csv {
		separator, record = ",", "\n"
	}
	if record == "\x00" {
		end = record
	}
	// A custom -R goes between records. Only -0 also changes the final newline.
	custom := output.unaligned && !output.expanded && record != "\n"
	pendingRecord := false
	startRecord := func() {
		if pendingRecord {
			out.WriteString(record)
		}
	}
	finishRecord := func() error {
		if custom {
			pendingRecord = true
			return nil
		}
		return out.WriteByte('\n')
	}
	field := func(i int, text string) {
		if i > 0 {
			out.WriteString(separator)
		}
		if !output.raw && !(output.file != nil && output.unaligned) {
			if csv {
				// Preserve CSV punctuation while escaping terminal controls.
				text = escapeControls(text)
			} else if !output.unaligned {
				text = alignedField(text)
			} else {
				text = safe(text)
			}
		}
		if csv && (text == `\.` || strings.ContainsAny(text, ",\"\r\n")) {
			out.WriteByte('"')
			out.WriteString(strings.ReplaceAll(text, `"`, `""`))
			out.WriteByte('"')
		} else {
			out.WriteString(text)
		}
	}
	fields := result.FieldDescriptions()
	pivot := output.pivot
	if pivot != nil && len(fields) != 3 {
		pivot.problem = "crosstab requires exactly three columns"
	}
	showTitle := !hidden && !output.tuples && len(fields) > 0 && !csv && output.title != ""
	if pivot == nil && showTitle {
		fmt.Fprintln(out, output.title)
	}
	if pivot == nil && !hidden && !output.tuples && !output.expanded && len(fields) > 0 {
		for i, f := range fields {
			field(i, f.Name)
		}
		finishRecord()
	}
	var rows int
	for result.NextRow() {
		if hidden {
			continue
		}
		if pivot != nil {
			pivot.add(result.Values())
			continue
		}
		rows++
		if output.unaligned && len(fields) == 0 {
			continue
		}
		startRecord()
		if output.expanded && !output.tuples {
			fmt.Fprintf(out, "-[ RECORD %d ]-\n", rows)
		}
		for i, cell := range result.Values() {
			if output.expanded {
				if i > 0 {
					out.WriteByte('\n')
				}
				field(0, fields[i].Name)
				out.WriteString(" | ")
				i = 0
			}
			if cell == nil {
				field(i, output.nullText())
			} else {
				field(i, string(cell))
			}
		}
		if err := finishRecord(); err != nil {
			return err
		}
	}
	tag, err := result.Close()
	*commandTag = tag.String()
	if err != nil {
		return errors.Join(err, out.Flush())
	}
	if pivot != nil {
		if pivot.problem != "" {
			return nil
		}
		if showTitle {
			fmt.Fprintln(out, output.title)
		}
		rows = len(pivot.rows.labels)
		if err := pivot.print(fields[0].Name, output, startRecord, field, finishRecord); err != nil {
			return err
		}
	}
	// A SELECT can return rows without columns.
	if !hidden && output.unaligned && (len(fields) > 0 || tag.Select()) {
		if !output.tuples && len(fields) == 0 {
			finishRecord()
		}
		if !csv && !output.tuples && !output.noFooter {
			startRecord()
			suffix := "s"
			if rows == 1 {
				suffix = ""
			}
			fmt.Fprintf(out, "(%d row%s)", rows, suffix)
			finishRecord()
		}
		if pendingRecord {
			out.WriteString(end)
		}
	} else if !hidden && !output.quiet {
		fmt.Fprintln(out, tag.String())
	}
	return out.Flush()
}

func describeQuery(db *pgconn.PgConn, sql string, output outputOptions) error {
	desc, err := db.Prepare(context.Background(), "", sql, nil)
	if err != nil {
		return err
	}
	if db.TxStatus() != 'T' {
		return errors.New("unexpected transaction state after Describe")
	}
	if len(desc.Fields) == 0 {
		_, err := fmt.Fprintln(output.writer(), "The command has no result columns.")
		return err
	}
	// Only numeric metadata goes into SQL. Column names are user input.
	values := make([]string, len(desc.Fields))
	params := make([][]byte, len(desc.Fields))
	for i, field := range desc.Fields {
		values[i] = fmt.Sprintf("(%d, $%d::text, %d::oid, %d)", i, i+1, field.DataTypeOID, field.TypeModifier)
		params[i] = []byte(field.Name)
	}
	var tag string
	return execute(db, "", `SELECT name AS "Column", pg_catalog.format_type(oid, modifier) AS "Type" FROM (VALUES `+strings.Join(values, ",")+`) AS f(pos,name,oid,modifier) ORDER BY pos`, params, output, &tag)
}
