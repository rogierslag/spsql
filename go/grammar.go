package main

import (
	_ "embed"
	"slices"
	"strconv"
	"strings"
	"sync"
)

// Generated from PostgreSQL's gram.y by tools/completion_grammar.py.
// Completion only. Never use parser predictions to authorize execution.
//
//go:embed grammar.txt
var grammarData string

type parseRow struct {
	fallback int
	hint     string
	groups   []map[int]int
}

func (r parseRow) action(symbol int) int {
	for _, group := range r.groups {
		if action, ok := group[symbol]; ok {
			return action
		}
	}
	return r.fallback
}

type syntaxTable struct {
	tokens   map[string]int
	keywords []string
	rules    [][2]int
	states   []parseRow
}

var syntax = sync.OnceValue(func() *syntaxTable {
	g := &syntaxTable{tokens: map[string]int{}}
	lines := strings.Split(strings.TrimSpace(grammarData), "\n")
	number := func(s string) int {
		n, err := strconv.Atoi(s)
		if err != nil {
			panic(err)
		}
		return n
	}
	pairs := func(line string) map[int]int {
		result := make(map[int]int)
		for pair := range slices.Chunk(strings.Fields(line), 2) {
			result[number(pair[0])] = number(pair[1])
		}
		return result
	}
	for pair := range slices.Chunk(strings.Fields(lines[0]), 2) {
		word := pair[0]
		g.tokens[word] = number(pair[1])
		if word[0] >= 'a' && word[0] <= 'z' {
			g.keywords = append(g.keywords, word)
		}
	}
	for pair := range slices.Chunk(strings.Fields(lines[1]), 2) {
		g.rules = append(g.rules, [2]int{number(pair[0]), number(pair[1])})
	}
	groups := make([]map[int]int, number(lines[2]))
	for i := range groups {
		groups[i] = pairs(lines[3+i])
	}
	for _, line := range lines[3+len(groups):] {
		fields := strings.Fields(line)
		row := parseRow{fallback: number(fields[0]), hint: fields[1]}
		for _, id := range fields[2:] {
			row.groups = append(row.groups, groups[number(id)])
		}
		g.states = append(g.states, row)
	}
	return g
})

// Reduce until the next token can shift. No PostgreSQL semantic actions run.
func (g *syntaxTable) shift(stack []int, token int) ([]int, string) {
	for {
		row := g.states[stack[len(stack)-1]]
		action := row.action(token)
		if action == 0 {
			return nil, ""
		}
		if action > 0 {
			return append(stack, action), row.hint
		}
		rule := g.rules[-action]
		stack = stack[:len(stack)-rule[1]]
		next := g.states[stack[len(stack)-1]].action(rule[0])
		if next <= 0 {
			return nil, ""
		}
		stack = append(stack, next)
	}
}

func tokenName(t, next string) string {
	switch t {
	case "not":
		if slices.Contains([]string{"between", "in", "like", "ilike", "similar"}, next) {
			return "NOT_LA"
		}
	case "nulls":
		if next == "first" || next == "last" {
			return "NULLS_LA"
		}
	case "with":
		if next == "time" || next == "ordinality" {
			return "WITH_LA"
		}
	case "without":
		if next == "time" {
			return "WITHOUT_LA"
		}
	case "format":
		if next == "json" {
			return "FORMAT_LA"
		}
	}
	if t[0] >= '0' && t[0] <= '9' {
		return "ICONST"
	}
	if t[0] == '\'' || t[0] == '$' {
		return "SCONST"
	}
	return t
}

func (g *syntaxTable) symbol(t, next string) int {
	if id, ok := g.tokens[tokenName(t, next)]; ok {
		return id
	}
	if letter(t[0]) || t[0] == '"' {
		return g.tokens["IDENT"]
	}
	return g.tokens["Op"]
}

// Predict the next keywords, ignoring grammar paths that only treat a keyword
// as an identifier. Keep the grammar role of each name for catalog completion.
func (g *syntaxTable) predict(t []string, cursor int, prefix string) ([]string, []string) {
	hints := make([]string, len(t))
	stack := []int{0}
	var words []string
	for i := 0; i < len(t); i++ {
		if i == cursor {

			for _, word := range g.keywords {
				if !strings.HasPrefix(word, prefix) {
					continue
				}
				for _, name := range []string{word, strings.ToUpper(word) + "_LA"} {
					id, ok := g.tokens[name]
					if !ok {
						continue
					}
					trial, _ := g.shift(slices.Clone(stack), id)
					if len(trial) > 0 && g.states[trial[len(trial)-1]].hint != "identifier" {
						words = append(words, strings.ToUpper(word))
						break
					}
				}
			}
		}
		next := ""
		if i+1 < len(t) {
			next = t[i+1]
		}
		word := t[i]
		if i+1 == cursor && (word == "nulls" || word == "not" || word == "with" || word == "without" || word == "format") {
			if _, h := g.shift(slices.Clone(stack), g.tokens[word]); h == "" {
				word = strings.ToUpper(word) + "_LA"
			}
		}
		var hint string
		stack, hint = g.shift(stack, g.symbol(word, next))
		if len(stack) == 0 {
			break
		}
		if word == "IDENT" || g.symbol(word, next) == g.tokens["IDENT"] || g.states[stack[len(stack)-1]].hint == "identifier" {
			hints[i] = hint
		}
	}
	return words, hints
}
