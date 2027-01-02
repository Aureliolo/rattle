//! The indentation-sensitive part of the reader, over borrowed physical lines.

use crate::inline::{reject_byte_order_mark, Inline};
use crate::scalar_block;
use crate::{Refused, Value, MAX_DEPTH, MAX_SIZE};
use std::collections::BTreeSet;

#[derive(Clone, Copy)]
/// The unconsumed portion of a physical line, at its original byte indentation.
struct Line<'a> {
    text: &'a str,
    number: usize,
    indent: usize,
    /// The place of the block scalar that this line opens, after its key or dash.
    block: Option<usize>,
}

impl<'a> Line<'a> {
    /// Names the reason at the first byte of this line or inline node.
    fn error(self, why: &'static str) -> Refused {
        Refused { line: self.number, column: self.indent + 1, why }
    }

    /// Starts a scalar or flow parser at the same source position.
    fn inline(self) -> Inline<'a> {
        Inline::new(self.text, self.number, self.indent + 1)
    }

    /// Skips an indicator and its separating whitespace, preserving the byte column.
    fn after(self, marker: usize) -> Line<'a> {
        let tail = &self.text[marker..];
        let text = tail.trim_start_matches([' ', '\t']);
        Line { text, number: self.number, indent: self.indent + marker + tail.len() - text.len(), block: self.block }
    }

    /// Reports whether the rest of the line is blank or a valid comment.
    fn empty(self) -> Result<bool, Refused> {
        if self.text.starts_with('#') {
            reject_byte_order_mark(self.text, self.number, self.indent + 1)?;
            return Ok(true);
        }
        Ok(self.text.is_empty())
    }

    /// Recognizes a block sequence indicator, not a dash in a scalar.
    fn dash(self) -> bool {
        self.text == "-" || self.text.starts_with("- ") || self.text.starts_with("-\t")
    }

    /// Recognizes a separated document marker at column one.
    fn marker(self, word: &str) -> bool {
        if self.indent != 0 {
            return false;
        }
        if let Some(tail) = self.text.strip_prefix(word) {
            return tail.is_empty() || starts_space(tail);
        }
        false
    }

    /// Reports whether the next line is a marker, not a collection entry.
    fn boundary(self) -> bool {
        self.marker("---") || self.marker("...")
    }
}

/// Reports whether the first byte is YAML flow separation whitespace.
fn starts_space(text: &str) -> bool {
    matches!(text.as_bytes().first(), Some(b' ' | b'\t'))
}

/// Checks the source limit and scans significant lines before forming a document.
pub(crate) fn read(text: &str) -> Result<Value, Refused> {
    if text.len() > MAX_SIZE {
        return Err(Refused { line: 1, column: 1, why: "document byte limit exceeded" });
    }
    let mut lines = Vec::new();
    let mut blocks = Vec::new();
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let raw = scalar_block::physical_lines(text);
    let mut index = 0;
    while index < raw.len() {
        let line = raw[index].text;
        index += 1;
        if let Some((at, _)) = line.char_indices().find(|(_, ch)| {
            matches!(ch, '\0'..='\u{8}' | '\u{a}'..='\u{1f}' | '\u{7f}'..='\u{84}' | '\u{86}'..='\u{9f}' | '\u{fffe}' | '\u{ffff}')
        }) {
            return Err(Refused { line: index, column: at + 1, why: "raw control character" });
        }
        let body = line.trim_start_matches([' ', '\t']);
        let indent = line.len() - body.len();
        let mut at = Line { text: body.trim_end_matches([' ', '\t']), number: index, indent, block: None };
        // Whitespace before a blank or comment-only line is separation, not indentation.
        if at.empty()? {
            continue;
        }
        if let Some(tab) = line[..indent].find('\t') {
            return Err(Refused { line: index, column: tab + 1, why: "tab in indentation" });
        }
        if at.boundary() {
            let tail = at.after(3);
            if !tail.empty()? {
                return Err(tail.error("content after document marker"));
            }
        }
        if let Some((parent, header)) = opens_block(at) {
            let (value, used) = scalar_block::read(header.text, header.number, header.indent + 1, parent, &raw[index..])?;
            index += used;
            at.block = Some(blocks.len());
            blocks.push(value);
        }
        lines.push(at);
    }
    Reader { lines, blocks, at: 0 }.document()
}

/// Finds a block scalar header after the dashes or the key of a line, with the indentation its
/// content has to pass: that of the key, or of the last dash. The content is not structure, so it
/// has to be taken before the other lines are looked at.
fn opens_block(line: Line<'_>) -> Option<(usize, Line<'_>)> {
    let header = |node: Line<'_>| node.text.starts_with(['|', '>']);
    let mut node = line;
    let mut dash = None;
    while node.dash() {
        dash = Some(node.indent);
        node = node.after(1);
    }
    if header(node) {
        return dash.map(|parent| (parent, node));
    }
    // A key that cannot be read is reported where the structure is read.
    let colon = node.inline().block_colon().ok().flatten()?;
    let value = node.after(colon + 1);
    header(value).then_some((node.indent, value))
}

/// Enters one block collection without letting block and flow nesting budgets diverge.
fn inside(line: Line<'_>, depth: usize) -> Result<usize, Refused> {
    if depth >= MAX_DEPTH {
        return Err(line.error("collection nesting limit exceeded"));
    }
    Ok(depth + 1)
}

/// Reads significant lines in order; an indentation change returns to the caller.
struct Reader<'a> {
    lines: Vec<Line<'a>>,
    /// The block scalars, each read with the line that opens it.
    blocks: Vec<String>,
    at: usize,
}

impl<'a> Reader<'a> {
    /// Looks at the next significant line without consuming it.
    fn next(&self) -> Option<Line<'a>> {
        self.lines.get(self.at).copied()
    }

    /// Reads the single root between optional document markers.
    fn document(mut self) -> Result<Value, Refused> {
        if self.next().is_some_and(|line| line.marker("---")) {
            self.at += 1;
        }
        let value = match self.next() {
            Some(line) if !line.boundary() => {
                self.at += 1;
                self.node(line, 0, None)?
            }
            _ => Value::Null,
        };
        if self.next().is_some_and(|line| line.marker("...")) {
            self.at += 1;
        }
        if let Some(line) = self.next() {
            return Err(line.error("unexpected indentation or another document"));
        }
        Ok(value)
    }

    /// Chooses a block collection or an inline value. A tab after a parent dash
    /// may separate an inline value but may not indent a block collection.
    fn node(&mut self, line: Line<'a>, depth: usize, tab: Option<usize>) -> Result<Value, Refused> {
        let dash = line.dash();
        let colon = if dash { None } else { line.inline().block_colon()? };
        if let Some(column) = tab {
            if dash || colon.is_some() {
                return Err(Refused { line: line.number, column, why: "tab in indentation" });
            }
        }
        if !dash && colon.is_none() {
            if let Some(value) = self.block(line) {
                return Ok(value);
            }
        }
        if dash {
            return self.sequence(line, inside(line, depth)?);
        }
        if let Some(colon) = colon {
            return self.mapping(line, colon, inside(line, depth)?);
        }
        line.inline().finish(depth)
    }

    /// The block scalar whose header this is.
    fn block(&mut self, value: Line<'a>) -> Option<Value> {
        if !value.text.starts_with(['|', '>']) {
            return None;
        }
        value.block.map(|at| Value::String(std::mem::take(&mut self.blocks[at])))
    }

    /// Reads a child on a following line only if it is farther indented than its parent.
    fn child(&mut self, parent: Line<'a>, depth: usize) -> Result<Value, Refused> {
        if let Some(line) = self.next() {
            if line.indent > parent.indent {
                self.at += 1;
                return self.node(line, depth, None);
            }
        }
        Ok(Value::Null)
    }

    /// Reads the value of a key that has none on its line. A list may stand at the key's own
    /// indentation, and everything else has to be farther in.
    fn value_below(&mut self, key: Line<'a>, depth: usize) -> Result<Value, Refused> {
        match self.next() {
            Some(line) if line.indent == key.indent && line.dash() => {
                self.at += 1;
                self.sequence(line, inside(line, depth)?)
            }
            _ => self.child(key, depth),
        }
    }

    /// Reads consecutive dashes at the first dash's indentation.
    fn sequence(&mut self, mut line: Line<'a>, depth: usize) -> Result<Value, Refused> {
        let mut items = Vec::new();
        loop {
            let item = line.after(1);
            let value = if item.empty()? {
                self.child(line, depth)?
            } else {
                let separator = &line.text[1..item.indent - line.indent];
                let tab = separator.find('\t').map(|at| line.indent + at + 2);
                self.node(item, depth, tab)?
            };
            items.push(value);
            match self.next() {
                Some(next) if next.indent == line.indent && next.dash() => {
                    line = next;
                    self.at += 1;
                }
                _ => break,
            }
        }
        Ok(Value::Sequence(items))
    }

    /// Reads equally indented pairs, keeping the written order and refusing a repeated key.
    fn mapping(&mut self, mut line: Line<'a>, mut colon: usize, depth: usize) -> Result<Value, Refused> {
        let mut pairs = Vec::new();
        let mut keys = BTreeSet::new();
        loop {
            let key = Inline::new(&line.text[..colon], line.number, line.indent + 1).block_key()?;
            if !keys.insert(key.clone()) {
                return Err(line.error("duplicate mapping key"));
            }
            let item = line.after(colon + 1);
            let value = if item.empty()? {
                self.value_below(line, depth)?
            } else if let Some(value) = self.block(item) {
                value
            } else {
                item.inline().finish(depth)?
            };
            pairs.push((key, value));
            match self.next() {
                Some(next) if next.indent == line.indent && !next.boundary() => {
                    if let Some(at) = next.inline().block_colon()? {
                        colon = at;
                        line = next;
                        self.at += 1;
                    } else {
                        break;
                    }
                }
                _ => break,
            }
        }
        Ok(Value::Mapping(pairs))
    }
}
