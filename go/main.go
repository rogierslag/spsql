package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/chzyer/readline"
	"github.com/jackc/pgx/v5/pgconn"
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
	flag.Usage = func() {
		fmt.Fprintln(os.Stderr, "Usage: spsql-go [postgresql://user@host/database] (or use PG* variables)")
	}
	flag.Parse()
	if flag.NArg() > 1 {
		flag.Usage()
		return errors.New("expected one connection string")
	}
	cfg, err := pgconn.ParseConfig(flag.Arg(0))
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
			fmt.Print(prompt)
			line, e := reader.ReadString('\n')
			if e == io.EOF && line != "" {
				e = nil
			}
			return line, e
		}
	}
	label := fmt.Sprintf("%s@%s/%s", cfg.User, db.Conn().RemoteAddr(), cfg.Database)
	fmt.Println("Use BEGIN; to start, end SQL statements with ; and quit with \\q.")
	var pending strings.Builder
	var scan scanner
	failed := false
	finish := func() error {
		if !interactive && (failed || scan.first != "" || scan.open()) {
			return errors.New("input failed or incomplete")
		}
		return nil
	}
	exec := func(sql string) error {
		err := execute(db, sql)
		if err != nil {
			var pgErr *pgconn.PgError
			if db.IsClosed() || !errors.As(err, &pgErr) {
				return fmt.Errorf("session stopped, verify any pending commit: %w", err)
			}
			failed = true
			fmt.Println(safe(err.Error()))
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
				fmt.Println("Refused. Use BEGIN; first.")
				continue
			}
			sql = "BEGIN"
		case command == "ROLLBACK":
			sql = "ROLLBACK"
		case state == "FAILED":
			failed = true
			fmt.Println("Refused. Use ROLLBACK; first.")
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
				fmt.Println("Commit cancelled.")
				continue
			}
			sql = "COMMIT"
		default:
			if !current.allowed() {
				failed = true
				fmt.Println("Refused. Unsupported statement.")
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

func execute(db *pgconn.PgConn, sql string) error {
	ctx := context.Background()
	// ExecParams enforces a single statement even with zero parameters.
	result := db.ExecParams(ctx, sql, nil, nil, nil, nil)
	out := bufio.NewWriter(os.Stdout)
	for i, f := range result.FieldDescriptions() {
		if i > 0 {
			out.WriteByte('\t')
		}
		out.WriteString(safe(f.Name))
	}
	if len(result.FieldDescriptions()) > 0 {
		out.WriteByte('\n')
	}
	for result.NextRow() {
		for i, cell := range result.Values() {
			if i > 0 {
				out.WriteByte('\t')
			}
			if cell == nil {
				out.WriteString("<NULL>")
			} else {
				out.WriteString(safe(string(cell)))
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
	if err == nil {
		fmt.Println(tag.String())
	}
	return err
}
