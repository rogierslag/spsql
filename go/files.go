package main

import (
	"context"
	_ "embed"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"regexp"
	"strings"
	"syscall"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgproto3"
)

//go:embed copy.regex
var copyPattern string
var copySyntax = regexp.MustCompile(strings.TrimSpace(copyPattern))
var pathSyntax = regexp.MustCompile("^[a-zA-Z0-9_./+ -]+$")

func localPath(arg string) (string, error) {
	path := arg
	if len(arg) >= 2 && arg[0] == '\'' && arg[len(arg)-1] == '\'' {
		path = arg[1 : len(arg)-1]
	} else if strings.Contains(arg, " ") {
		return "", errors.New("quote filenames containing spaces")
	}
	if !pathSyntax.MatchString(path) || path == "-" || strings.TrimSpace(path) == "" {
		return "", errors.New("expected a local filename")
	}
	return path, nil
}

func localFile(arg string, input bool) (*os.File, error) {
	path, err := localPath(arg)
	if err != nil {
		return nil, err
	}
	if !input {
		return os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	}
	return openInput(path)
}

func openInput(path string) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() {
		f.Close()
		return nil, errors.New("expected a regular file")
	}
	return f, nil
}

func (o outputOptions) writer() *os.File {
	if o.file != nil {
		return o.file
	}
	return os.Stdout
}

func (o *outputOptions) fileCommand(cmd, arg, sql string) error {
	save := cmd == "\\w" || cmd == "\\write"
	if save && sql == "" {
		return errors.New("query buffer is empty")
	}
	var file *os.File
	if save || arg != "" {
		f, err := localFile(arg, false)
		if err != nil {
			return err
		}
		file = f
	}
	if save {
		_, err := file.WriteString(sql)
		return errors.Join(err, file.Close())
	}
	old := o.file
	o.file = file
	if old != nil {
		return old.Close()
	}
	return nil
}

// The outer parentheses must enclose the entire query. Reject ambiguous
// quoting and comments so the query cannot supply its own COPY destination.
func enclosed(query string) bool {
	if strings.ContainsAny(query, "$\\;\r\n") || strings.Contains(query, "--") || strings.Contains(query, "/*") {
		return false
	}
	depth := 0
	var quote rune
	for i, c := range query {
		if quote != 0 {
			if c == quote {
				quote = 0
			}
			continue
		}
		switch c {
		case '\'', '"':
			quote = c
		case '(':
			depth++
		case ')':
			depth--
			if depth == 0 && i != len(query)-1 {
				return false
			}
		}
	}
	return depth == 0 && quote == 0
}

type transfer struct {
	sql   string
	input bool
	file  *os.File
}

func parseCopy(arg string) (*transfer, error) {
	m := copySyntax.FindStringSubmatch(arg)
	if m == nil || !asciiSyntax(arg) || strings.ContainsRune(arg, '`') {
		return nil, errors.New("unsupported COPY arguments")
	}
	input := strings.EqualFold(m[2], "from")
	if m[1][0] == '(' && (input || !enclosed(m[1])) {
		return nil, errors.New("expected a single parenthesized query for export")
	}
	t := &transfer{input: input, sql: "COPY " + m[1], file: os.Stdout}
	if input {
		t.sql += " FROM STDIN"
	} else {
		t.sql += " TO STDOUT"
	}
	if m[4] != "" {
		t.sql += " WITH (FORMAT CSV"
		if strings.Contains(strings.ToUpper(m[4]), "HEADER") {
			t.sql += ", HEADER"
		}
		t.sql += ")"
	}
	if !input && strings.EqualFold(m[3], "stdout") {
		return t, nil
	}
	if strings.EqualFold(m[3], "stdin") || strings.EqualFold(m[3], "stdout") || strings.EqualFold(m[3], "program") {
		return nil, errors.New("expected a local filename")
	}
	f, err := localFile(m[3], input)
	if err != nil {
		return nil, err
	}
	t.file = f
	return t, nil
}

func asciiSyntax(s string) bool {
	return strings.IndexFunc(s, func(r rune) bool { return r >= 128 }) < 0
}

func (t *transfer) send(ctx context.Context, front *pgproto3.Frontend) (local, transport error) {
	buf := make([]byte, 64*1024)
	for ctx.Err() == nil {
		n, err := t.file.Read(buf)
		if n > 0 {
			front.Send(&pgproto3.CopyData{Data: buf[:n]})
			if err := front.Flush(); err != nil {
				return nil, err
			}
		}
		if err == io.EOF {
			front.Send(&pgproto3.CopyDone{})
			return nil, nil
		}
		if err != nil {
			front.Send(&pgproto3.CopyFail{Message: "local read failed"})
			return err, nil
		}
	}
	front.Send(&pgproto3.CopyFail{Message: "import cancelled"})
	return ctx.Err(), nil
}

// The pgconn COPY helpers use simple queries. Keep Parse/Bind/Execute
// and wait for ReadyForQuery even when the local destination fails.
func (t *transfer) run(db *pgconn.PgConn) (tag string, local, fatal error) {
	// A closed stdout pipe must follow the same recovery path as a full disk.
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGPIPE)
	defer stop()
	defer func() {
		if t.file != os.Stdout {
			if !t.input && local == nil && fatal == nil {
				local = t.file.Sync()
			}
			local = errors.Join(local, t.file.Close())
		}
		if !t.input && (fatal != nil || local != nil || tag == "") {
			fmt.Fprintln(os.Stderr, "Incomplete export.")
		}
	}()
	front := db.Frontend()
	front.SendParse(&pgproto3.Parse{Query: t.sql})
	front.SendBind(&pgproto3.Bind{})
	front.SendExecute(&pgproto3.Execute{})
	syncPending := t.input
	if syncPending {
		front.Send(&pgproto3.Flush{})
	} else {
		front.SendSync(&pgproto3.Sync{})
	}
	if err := front.Flush(); err != nil {
		return "", nil, err
	}
	var server error
	for {
		msg, err := db.ReceiveMessage(context.Background())
		if err != nil {
			return "", local, fmt.Errorf("COPY connection lost: %v", err)
		}
		switch m := msg.(type) {
		case *pgproto3.ParseComplete, *pgproto3.BindComplete, *pgproto3.NoticeResponse, *pgproto3.NotificationResponse, *pgproto3.ParameterStatus:
			continue
		case *pgproto3.CopyInResponse:
			if !syncPending {
				return "", local, errors.New("unexpected COPY input")
			}
			local, err = t.send(ctx, front)
			if err != nil {
				return "", local, err
			}
		case *pgproto3.CopyOutResponse, *pgproto3.CopyDone:
			if t.input {
				return "", local, errors.New("unexpected COPY output")
			}
		case *pgproto3.CopyData:
			if t.input {
				return "", local, errors.New("unexpected COPY data")
			}
			if local == nil && ctx.Err() == nil {
				_, local = t.file.Write(m.Data)
			}
		case *pgproto3.CommandComplete:
			tag = string(m.CommandTag)
		case *pgproto3.ErrorResponse:
			server = pgconn.ErrorResponseToPgError(m)
		case *pgproto3.ReadyForQuery:
			if server == nil && (tag == "" || m.TxStatus != 'T') {
				return "", local, errors.New("unexpected COPY completion")
			}
			return tag, errors.Join(local, ctx.Err()), server
		default:
			return "", local, errors.New("unexpected COPY response")
		}
		if syncPending {
			front.SendSync(&pgproto3.Sync{})
			if err := front.Flush(); err != nil {
				return "", local, err
			}
			syncPending = false
		}
	}
}
