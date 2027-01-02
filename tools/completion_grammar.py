"""Generate go/grammar.txt from a PostgreSQL source checkout (REL_19_0).

Run python3 tools/completion_grammar.py /path/to/postgres/src with Bison 3.8.2.
Only the grammar data ships with spsql. See go/postgres-copyright.txt.
"""
from collections import defaultdict
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

source = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as work:
    subprocess.run(["bison", "-Wno-deprecated", "--xml=grammar.xml",
                    source / "backend/parser/gram.y"], cwd=work, check=True)
    root = ElementTree.parse(Path(work) / "grammar.xml")

symbols = {t.get("name"): int(t.get("symbol-number"))
           for tag in ("terminals/terminal", "nonterminals/nonterminal")
           for t in root.findall("grammar/" + tag)}
keywords = re.findall(r'PG_KEYWORD\("([^"]+)", (\w+)', (source / "include/parser/kwlist.h").read_text())
tokens = {word: symbols[name] for word, name in keywords}
for name, number in symbols.items():
    if name.startswith("'"):
        tokens[name[1:-1]] = number
for name in "IDENT SCONST ICONST FCONST PARAM Op NOT_LA NULLS_LA FORMAT_LA WITH_LA WITHOUT_LA".split():
    tokens[name] = symbols[name]
for op, name in {"::": "TYPECAST", ":=": "COLON_EQUALS", "=>": "EQUALS_GREATER",
                 "<=": "LESS_EQUALS", ">=": "GREATER_EQUALS", "!=": "NOT_EQUALS",
                 "<>": "NOT_EQUALS"}.items():
    tokens[op] = symbols[name]

rules = [(r.findtext("lhs"), len(r.findall("rhs/symbol"))) for r in root.findall("grammar/rules/rule")]

# Classify identifier positions using the nonterminals reachable before shifting IDENT.
hints = {
    "var_name": "setting", "RoleSpec": "role", "cursor_name": "cursor",
    "GenericType": "type", "relation_expr": "relation", "qualified_name": "relation",
    "columnref": "expression", "func_name": "function", "any_name": "object",
    "insert_column_item": "insert", "set_target": "column", "index_elem": "column",
    "columnElem": "column", "stats_param": "column", "part_elem": "column",
    "attr_name": "attribute", "ColId": "name",
}
# Positive entries shift/goto, negative entries reduce. Group identical transitions
# shared by many states (in particular the hundreds of keywords legal as names).
by_action = defaultdict(list)
states = []
for state in root.findall("automaton/state"):
    number = int(state.get("number"))
    assert number == len(states)
    row = {t.get("symbol"): int(t.get("state")) for t in state.findall("actions/transitions/transition")}
    for r in state.findall("actions/reductions/reduction"):
        if r.get("enabled") == "true":
            row[r.get("symbol")] = 0 if r.get("rule") == "accept" else -int(r.get("rule"))
    for err in state.findall("actions/errors/error"):
        row[err.get("symbol")] = 0
    default = row.pop("$default", 0)
    hint = next((hint for symbol, hint in hints.items() if symbol in row), "-")
    if default < 0 and rules[-default][0].endswith("_keyword"):
        hint = "identifier"
    states.append([default, hint])
    for key, action in row.items():
        by_action[symbols[key], action].append(number)

groups = defaultdict(list)
for pair, members in by_action.items():
    groups[tuple(members)].extend(pair)
for group, members in enumerate(groups):
    for state in members:
        states[state].append(group)

with Path("go/grammar.txt").open("w") as out:
    print(*(item for pair in tokens.items() for item in pair), file=out)
    print(*(item for lhs, length in rules for item in (symbols[lhs], length)), file=out)
    print(len(groups), file=out)
    for row in groups.values():
        print(*row, file=out)
    for row in states:
        print(*row, file=out)
