package main

import (
	"bufio"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
)

type scriptFile struct {
	path   string
	file   *os.File
	info   os.FileInfo
	reader *bufio.Reader
	parent []branch
}

type branch struct{ eligible, active, taken, otherwise bool }

type scriptInput struct {
	files       []scriptFile
	branches    []branch
	key         string
	scripted    bool
	stopOnError bool
	topFile     bool
	skipped     scanner
}

func (s *scriptInput) include(arg string, relative bool) error {
	if len(s.files) >= 32 {
		return errors.New("include nesting limit exceeded")
	}
	path, err := localPath(arg)
	if err != nil {
		return err
	}
	if relative && len(s.files) > 0 && !filepath.IsAbs(path) {
		dir, _ := filepath.Split(s.files[len(s.files)-1].path)
		path = dir + path
	}
	return s.push(path)
}

func (s *scriptInput) push(path string) error {
	f, err := openInput(path)
	if err != nil {
		return err
	}
	info, err := f.Stat()
	if err != nil {
		f.Close()
		return err
	}
	for _, ancestor := range s.files {
		if os.SameFile(info, ancestor.info) {
			f.Close()
			return errors.New("recursive include")
		}
	}
	s.files = append(s.files, scriptFile{path, f, info, bufio.NewReader(f), s.branches})
	s.branches = nil
	return nil
}

func (s *scriptInput) pop() {
	i := len(s.files) - 1
	s.files[i].file.Close()
	s.branches = s.files[i].parent
	s.files = s.files[:i]
}

func (s *scriptInput) read() (string, error) {
	line, err := s.files[len(s.files)-1].reader.ReadString('\n')
	if err == io.EOF && line != "" {
		err = nil
	}
	return line, err
}

func (s *scriptInput) active() bool {
	return len(s.branches) == 0 || s.branches[len(s.branches)-1].active
}

func (s *scriptInput) finish() error {
	if len(s.branches) != 0 {
		return errors.New("missing \\endif")
	}
	if s.key != "" {
		return errors.New("missing \\unrestrict")
	}
	return nil
}

func condition(arg string, v variables) (bool, error) {
	if name, ok := strings.CutPrefix(arg, ":"); ok {
		arg = v[name]
	}
	return boolean(arg)
}

func boolean(arg string) (bool, error) {
	switch strings.ToLower(arg) {
	case "1", "t", "tr", "tru", "true", "y", "ye", "yes", "on":
		return true, nil
	case "0", "f", "fa", "fal", "fals", "false", "n", "no", "of", "off":
		return false, nil
	}
	return false, errors.New("expected a Boolean condition")
}

// Only evaluate conditions that can still select a branch.
func (s *scriptInput) control(cmd, arg string, v variables, busy bool) (bool, error) {
	switch cmd {
	case "\\if", "\\elif", "\\else", "\\endif":
	case "\\i", "\\include", "\\ir", "\\include_relative", "\\restrict", "\\unrestrict":
		if !s.active() {
			return true, nil
		}
	default:
		return false, nil
	}
	if busy {
		return true, errors.New("script command requires an empty query buffer")
	}
	s.scripted = true
	switch cmd {
	case "\\i", "\\include", "\\ir", "\\include_relative":
		return true, s.include(arg, cmd == "\\ir" || cmd == "\\include_relative")
	case "\\restrict":
		if arg == "" || strings.IndexFunc(arg, func(r rune) bool { return r > 127 || !ident(byte(r)) || r == '_' }) >= 0 {
			return true, errors.New("expected an alphanumeric restriction key")
		}
		s.key = arg
		return true, nil
	case "\\unrestrict":
		return true, errors.New("not restricted")
	case "\\if":
		s.branches = append(s.branches, branch{eligible: s.active()})
	}
	if len(s.branches) == 0 {
		return true, errors.New("unexpected conditional command")
	}
	b := &s.branches[len(s.branches)-1]
	if (cmd == "\\else" || cmd == "\\endif") && arg != "" {
		return true, errors.New("unexpected conditional argument")
	}
	if cmd == "\\endif" {
		s.branches = s.branches[:len(s.branches)-1]
		return true, nil
	}
	if b.otherwise {
		return true, errors.New("unexpected branch after else")
	}
	b.otherwise = cmd == "\\else"
	b.active = b.eligible && !b.taken
	if b.active && !b.otherwise {
		value, err := condition(arg, v)
		if err != nil {
			return true, err
		}
		b.active = value
	}
	b.taken = b.taken || b.active
	return true, nil
}
