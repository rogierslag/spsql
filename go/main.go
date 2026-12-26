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
             ('idle_in_transaction_session_timeout', 300000)) AS limits(name, cap_ms)
USING (name)`

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run() error {
	var output outputOptions
	dsn, err := output.connectionArgs(os.Args[1:])
	if errors.Is(err, pflag.ErrHelp) {
		return nil
	}
	if err != nil {
		return err
	}
	cfg, err := pgconn.ParseConfig(dsn)
	if err != nil {
		return errors.New("invalid connection settings")
	}
	cfg.RuntimeParams["application_name"] = "spsql-go"
	ctx := context.Background()
	db, err := pgconn.ConnectConfig(ctx, cfg)
	if err != nil {
		return err
	}
	defer db.Close(ctx)
	var read func(string) (string, error)
	interactive := readline.IsTerminal(int(os.Stdin.Fd()))
	output.raw = output.unaligned && !readline.IsTerminal(int(os.Stdout.Fd()))
	if interactive {
		terminal, err := readline.NewEx(&readline.Config{DisableAutoSaveHistory: true, HistoryLimit: 100})
		if err != nil {
			return err
		}
		defer terminal.Close()
		read = func(prompt string) (string, error) {
			terminal.SetPrompt(prompt)
			line, e := terminal.Readline()
			if e == nil && strings.HasSuffix(prompt, "> ") && line != "" {
				terminal.SaveHistory(line)
			}
			return line, e
		}
	} else {
		reader := bufio.NewReader(os.Stdin)
		read = func(prompt string) (string, error) {
			if !output.quiet {
				fmt.Print(prompt)
			} else if strings.HasPrefix(prompt, "Type ") {
				fmt.Fprint(os.Stderr, prompt)
			}
			line, e := reader.ReadString('\n')
			if e == io.EOF && line != "" {
				e = nil
			}
			return line, e
		}
	}
	label := fmt.Sprintf("%s@%s/%s", cfg.User, db.Conn().RemoteAddr(), cfg.Database)
	if !output.quiet {
		fmt.Println("Use BEGIN; to start, end SQL statements with ; and quit with \\q.")
	}
	var pending strings.Builder
	var scan scanner
	failed := false
	finish := func() error {
		if !interactive && db.TxStatus() != 'I' {
			return errors.New("uncommitted transaction at end of input, disconnecting")
		}
		if !interactive && (failed || scan.first != "" || scan.open()) {
			return errors.New("input failed or incomplete")
		}
		return nil
	}
	exec := func(sql string) error {
		err := execute(db, sql, output)
		if err != nil {
			var pgErr *pgconn.PgError
			if db.IsClosed() || !errors.As(err, &pgErr) {
				return fmt.Errorf("session stopped, verify any pending commit: %w", err)
			}
			failed = true
			fmt.Fprintln(os.Stderr, safe(err.Error()))
		}
		return nil
	}
	for {
		if db.ParameterStatus("standard_conforming_strings") != "on" || db.ParameterStatus("client_encoding") != "UTF8" {
			return errors.New("requires UTF8 and standard_conforming_strings=on")
		}
		state := map[byte]string{'I': "LOCKED", 'T': "TX", 'E': "FAILED"}[db.TxStatus()]
		if db.IsClosed() || state == "" {
			return errors.New("connection unavailable")
		}
		prompt := fmt.Sprintf("%s [%s]> ", safe(label), state)
		if pending.Len() != 0 {
			prompt = "... "
		}
		line, e := read(prompt)
		if errors.Is(e, readline.ErrInterrupt) {
			pending.Reset()
			scan = scanner{}
			continue
		}
		if e == io.EOF {
			return finish()
		}
		if e != nil {
			return e
		}
		s := strings.TrimSpace(line)
		if !scan.open() && s == "\\q" {
			return finish()
		}
		if !scan.open() && s == "\\r" {
			pending.Reset()
			scan = scanner{}
			continue
		}
		line = strings.TrimSuffix(line, "\n") + "\n"
		if !utf8.ValidString(line) || strings.IndexByte(line, 0) >= 0 {
			return errors.New("invalid SQL input")
		}
		pending.WriteString(line)
		if !scan.feed(line) {
			if scan.first == "" && !scan.open() {
				pending.Reset()
			}
			continue
		}
		sql := pending.String()
		current := scan
		pending.Reset()
		scan = scanner{}
		command := current.command()
		switch {
		case state == "LOCKED":
			if command != "BEGIN" {
				failed = true
				fmt.Fprintln(os.Stderr, "Refused. Use BEGIN; first.")
				continue
			}
			sql = "BEGIN"
		case command == "ROLLBACK":
			sql = "ROLLBACK"
		case state == "FAILED":
			failed = true
			fmt.Fprintln(os.Stderr, "Refused. Use ROLLBACK; first.")
			continue
		case command == "COMMIT":
			var token [4]byte
			if _, err := rand.Read(token[:]); err != nil {
				return err
			}
			code := fmt.Sprintf("%x", token)
			answer, e := read("Type " + code + " to commit: ")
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
		}
		if err := exec(sql); err != nil {
			return err
		}
		if sql == "BEGIN" && db.TxStatus() == 'T' {
			if err := exec(transactionLimits); err != nil {
				return err
			}
		}
	}
}

func safe(s string) string {
	q := strconv.Quote(s)
	return q[1 : len(q)-1]
}

func execute(db *pgconn.PgConn, sql string, output outputOptions) error {
	// ExecParams enforces a single statement even with zero parameters.
	result := db.ExecParams(context.Background(), sql, nil, nil, nil, nil)
	hidden := sql == transactionLimits && output.quiet
	out := bufio.NewWriter(os.Stdout)
	field := func(i int, text string) {
		if i > 0 {
			out.WriteString(output.separator)
		}
		if !output.raw {
			text = safe(text)
		}
		out.WriteString(text)
	}
	fields := result.FieldDescriptions()
	if !hidden && !output.tuples && len(fields) > 0 {
		for i, f := range fields {
			field(i, f.Name)
		}
		out.WriteByte('\n')
	}
	var rows int
	for result.NextRow() {
		if hidden {
			continue
		}
		rows++
		if output.unaligned && len(fields) == 0 {
			continue
		}
		for i, cell := range result.Values() {
			if cell == nil && !output.unaligned {
				field(i, "<NULL>")
			} else {
				field(i, string(cell))
			}
		}
		if err := out.WriteByte('\n'); err != nil {
			return err
		}
	}
	tag, err := result.Close()
	if flushErr := out.Flush(); flushErr != nil {
		return flushErr
	}
	if err != nil {
		return err
	}
	// A SELECT can return rows without columns.
	if !hidden && output.unaligned && (len(fields) > 0 || tag.Select()) {
		if !output.tuples {
			if len(fields) == 0 {
				fmt.Println()
			}
			suffix := "s"
			if rows == 1 {
				suffix = ""
			}
			fmt.Printf("(%d row%s)\n", rows, suffix)
		}
	} else if !output.quiet {
		fmt.Println(tag.String())
	}
	return nil
}
