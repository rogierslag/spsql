package main

// Index both axes in arrival order. Only populated cells retain values.
type axis struct {
	labels []label
	index  map[label]int
}
type label struct {
	text string
	null bool
}

func (a *axis) add(value []byte) int {
	key := label{string(value), value == nil}
	if i, ok := a.index[key]; ok {
		return i
	}
	if a.index == nil {
		a.index = make(map[label]int)
	}
	i := len(a.labels)
	a.index[key] = i
	a.labels = append(a.labels, key)
	return i
}

type crosstab struct {
	rows, columns axis
	cells         map[[2]int]label
	bytes         int
	problem       string
}

func (p *crosstab) add(values [][]byte) {
	if p.problem != "" {
		return
	}
	for _, v := range values {
		p.bytes += len(v)
	}
	if p.bytes > 8<<20 {
		p.problem = "crosstab input exceeds 8 MiB"
		return
	}
	key := [2]int{p.rows.add(values[0]), p.columns.add(values[1])}
	if len(p.columns.labels) > 100 || len(p.rows.labels)*len(p.columns.labels) > 100000 {
		p.problem = "crosstab exceeds 100 columns or 100000 cells"
		return
	}
	if _, ok := p.cells[key]; ok {
		p.problem = "duplicate crosstab cell"
		return
	}
	if p.cells == nil {
		p.cells = make(map[[2]int]label)
	}
	p.cells[key] = label{string(values[2]), values[2] == nil}
}

func (p *crosstab) print(header string, output outputOptions, start func(), field func(int, string), finish func() error) error {
	show := func(i int, v label) {
		if v.null {
			field(i, output.nullText())
		} else {
			field(i, v.text)
		}
	}
	if !output.tuples {
		field(0, header)
		for i, col := range p.columns.labels {
			show(i+1, col)
		}
		if err := finish(); err != nil {
			return err
		}
	}
	for i, row := range p.rows.labels {
		start()
		show(0, row)
		for j := range p.columns.labels {
			show(j+1, p.cells[[2]int{i, j}])
		}
		if err := finish(); err != nil {
			return err
		}
	}
	return nil
}
