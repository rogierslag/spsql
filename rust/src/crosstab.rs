use std::collections::HashMap;

#[derive(Default)]
struct Axis {
    labels: Vec<Option<String>>,
    index: HashMap<Option<String>, usize>,
}

impl Axis {
    fn add(&mut self, label: Option<String>) -> usize {
        *self.index.entry(label.clone()).or_insert_with(|| {
            self.labels.push(label);
            self.labels.len() - 1
        })
    }
}

// Index both axes in arrival order. Only populated cells retain values.
#[derive(Default)]
pub struct Crosstab {
    header: Option<String>,
    rows: Axis,
    columns: Axis,
    cells: HashMap<(usize, usize), Option<String>>,
    bytes: usize,
    pub problem: Option<&'static str>,
}

impl Crosstab {
    pub fn header(&mut self, name: &str) {
        self.header = Some(name.to_owned())
    }
    pub fn add(&mut self, values: [Option<&str>; 3]) {
        self.bytes += values.iter().flatten().map(|v| v.len()).sum::<usize>();
        if self.bytes > 8 << 20 {
            self.problem = Some("crosstab input exceeds 8 MiB");
            return;
        }
        let [row, col, value] = values.map(|v| v.map(str::to_owned));
        let key = (self.rows.add(row), self.columns.add(col));
        if self.columns.labels.len() > 100
            || self.rows.labels.len() * self.columns.labels.len() > 100000
        {
            self.problem = Some("crosstab exceeds 100 columns or 100000 cells");
        } else if self.cells.insert(key, value).is_some() {
            self.problem = Some("duplicate crosstab cell");
        }
    }

    pub fn render(
        &mut self,
        format: &crate::options::Output,
        mut record: impl FnMut(&[&str]) -> std::io::Result<()>,
    ) -> std::io::Result<usize> {
        let Some(header) = &self.header else {
            self.problem = Some("crosstab requires exactly three columns");
            return Ok(0);
        };
        if self.problem.is_some() {
            return Ok(0);
        }
        let null = format.null_text();
        let mut line = Vec::new();
        if !format.tuples {
            line.push(header.as_str());
            line.extend(
                self.columns
                    .labels
                    .iter()
                    .map(|col| col.as_deref().unwrap_or(null)),
            );
            record(&line)?;
        }
        for (i, row) in self.rows.labels.iter().enumerate() {
            line.clear();
            line.push(row.as_deref().unwrap_or(null));
            for j in 0..self.columns.labels.len() {
                line.push(match self.cells.get(&(i, j)) {
                    Some(v) => v.as_deref().unwrap_or(null),
                    None => "",
                });
            }
            record(&line)?;
        }
        Ok(self.rows.labels.len())
    }
}
