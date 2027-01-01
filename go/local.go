package main

import (
	_ "embed"
	"fmt"
	"os"
	"strings"
	"unicode"

	"github.com/chzyer/readline"
)

//go:embed help.txt
var sqlHelp string

//go:embed postgres-copyright.txt
var copyright string

func refusal(line string) string {
	switch strings.Fields(line)[0] {
	case `\;`:
		return `Send one statement at a time.`
	case `\watch`:
		return `\watch requires LOCKED.`
	case `\gexec`:
		return `Automatic execution is disabled. Use \g with a new query.`
	case `\!`, `\getenv`, `\setenv`:
		return `Shell and environment commands are disabled.`
	case `\cd`:
		return `The working directory is fixed. Use an explicit path.`
	case `\startpipeline`, `\sendpipeline`, `\syncpipeline`, `\endpipeline`, `\flushrequest`, `\flush`, `\getresults`:
		return `Pipelines are disabled. Wait for each statement to finish.`
	case `\encoding`:
		return "Only UTF8 is supported."
	case `\s`:
		return `History stays in memory. Use \w to save the current query.`
	default:
		return `Unsupported command or arguments. Use \? for help.`
	}
}

func (o *outputOptions) local(command, arg string) bool {
	if strings.ContainsRune(arg, '`') || strings.IndexFunc(arg, unicode.IsControl) >= 0 {
		return false
	}
	switch command {
	case "\\encoding":
		if arg == "" {
			fmt.Println("UTF8")
		} else if !strings.EqualFold(arg, "UTF8") {
			return false
		}
	case "\\copyright":
		if arg != "" {
			return false
		}
		fmt.Print(copyright)
	case "\\h", "\\help":
		topic := strings.ToUpper(strings.TrimSuffix(arg, ";"))
		found := false
		for _, line := range strings.Split(strings.TrimSpace(sqlHelp), "\n") {
			if topic == "*" || strings.HasPrefix(line, topic) {
				fmt.Println(line)
				found = true
			}
		}
		return found
	case "\\echo", "\\qecho", "\\warn":
		out := os.Stdout
		if command == "\\qecho" {
			out = o.writer()
		}
		if command == "\\warn" {
			out = os.Stderr
		}
		if arg == "-n" || strings.HasPrefix(arg, "-n ") {
			arg = strings.TrimPrefix(strings.TrimPrefix(arg, "-n"), " ")
		} else {
			arg += "\n"
		}
		_, err := out.WriteString(arg)
		return err == nil
	case "\\a":
		if arg != "" {
			return false
		}
		o.format(!o.unaligned)
	case "\\t":
		return toggle(&o.tuples, arg)
	case "\\C":
		o.title = arg
	case "\\f":
		o.separator = arg
		o.customSeparator = true
	case "\\pset":
		key, value, _ := strings.Cut(arg, " ")
		value = strings.TrimSpace(value)
		switch key {
		case "":
			format := "aligned"
			if o.csv {
				format = "csv"
			} else if o.unaligned {
				format = "unaligned"
			}
			fmt.Printf("format %s\ntuples_only %t\nexpanded %t\nfieldsep %s\ntitle %s\nnull %s\nfooter %t\n", format, o.tuples, o.expanded, safe(o.separator), o.title, o.nullText(), !o.noFooter)
		case "format":
			if value != "aligned" && value != "unaligned" {
				return false
			}
			o.format(value == "unaligned")
		case "tuples_only":
			return toggle(&o.tuples, value)
		case "expanded":
			return toggle(&o.expanded, value)
		case "footer":
			enabled := !o.noFooter
			if !toggle(&enabled, value) {
				return false
			}
			o.noFooter = !enabled
		case "fieldsep":
			o.separator = value
			o.customSeparator = true
		case "title":
			o.title = value
		case "null":
			o.null = &value
		default:
			return false
		}
	default:
		return false
	}
	return true
}

func toggle(setting *bool, value string) bool {
	if value != "" && value != "on" && value != "off" {
		return false
	}
	*setting = value == "on" || value == "" && !*setting
	return true
}

func (o *outputOptions) format(unaligned bool) {
	o.csv = false
	o.unaligned = unaligned
	o.raw = unaligned && !readline.IsTerminal(int(os.Stdout.Fd()))
	if !o.customSeparator {
		o.separator = "\t"
		if unaligned {
			o.separator = "|"
		}
	}
}

func (o outputOptions) nullText() string {
	if o.null != nil {
		return *o.null
	}
	if o.unaligned {
		return ""
	}
	return "<NULL>"
}
