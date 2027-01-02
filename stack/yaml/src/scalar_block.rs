// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! Block scalars, YAML 1.2.2 section 8.1: text over several lines, literal with `|` or folded
//! with `>`. Their content is taken as it stands, so it is read before the structure around it.

use crate::inline::reject_byte_order_mark;
use crate::Refused;

/// A physical line without its line break.
#[derive(Clone, Copy)]
pub(crate) struct Raw<'a> {
    pub(crate) text: &'a str,
    /// Whether a line break follows. Only the last line of a source may lack one.
    ended: bool,
}

/// The lines of a source, each without its LF or CRLF.
pub(crate) fn physical_lines(text: &str) -> Vec<Raw<'_>> {
    text.split_inclusive('\n')
        .map(|line| {
            let (body, ended) = match line.strip_suffix('\n') {
                Some(body) => (body, true),
                None => (line, false),
            };
            Raw { text: body.strip_suffix('\r').unwrap_or(body), ended }
        })
        .collect()
}

/// What happens to the line breaks at the end.
#[derive(Clone, Copy, PartialEq)]
enum Chomping {
    /// `-`: none is kept.
    Strip,
    /// No indicator: one is kept.
    Clip,
    /// `+`: all are kept.
    Keep,
}

/// Reads the scalar whose header starts at the given line and column. `parent` is the
/// indentation that the content has to pass, and `below` the lines after the header. Returns the
/// text and the number of lines it took.
pub(crate) fn read(
    header: &str,
    line: usize,
    column: usize,
    parent: usize,
    below: &[Raw<'_>],
) -> Result<(String, usize), Refused> {
    let refuse = |why| Refused { line, column, why };
    let folded = header.starts_with('>');
    let mut chomping = Chomping::Clip;
    let mut indent = None;
    let mut rest = &header[1..];
    loop {
        match rest.as_bytes().first() {
            Some(b'-') if chomping == Chomping::Clip => chomping = Chomping::Strip,
            Some(b'+') if chomping == Chomping::Clip => chomping = Chomping::Keep,
            Some(&digit @ b'1'..=b'9') if indent.is_none() => indent = Some(parent + usize::from(digit - b'0')),
            _ => break,
        }
        rest = &rest[1..];
    }
    let comment = rest.trim_start_matches([' ', '\t']);
    if !comment.is_empty() && (comment.len() == rest.len() || !comment.starts_with('#')) {
        return Err(refuse("unexpected text in a block scalar header"));
    }
    reject_byte_order_mark(comment, line, column + header.len() - comment.len())?;

    let mut out = String::new();
    // The empty lines since the last line of text, and what that line was.
    let mut empty = 0;
    let mut widest_empty = 0;
    let mut last: Option<(bool, bool)> = None;
    let mut used = 0;
    for (offset, raw) in below.iter().enumerate() {
        let number = line + 1 + offset;
        let spaces = raw.text.len() - raw.text.trim_start_matches(' ').len();
        let blank = spaces == raw.text.len();
        if blank && indent.is_none_or(|indent| spaces <= indent) {
            widest_empty = widest_empty.max(spaces);
            empty += usize::from(raw.ended || !raw.text.is_empty());
            used += 1;
            continue;
        }
        // A tab indents nothing: a line that is not the text's has only spaces before its tab.
        let tabbed = raw.text[spaces..].starts_with('\t') && indent.map_or(spaces <= parent, |indent| spaces < indent);
        if tabbed {
            return Err(Refused { line: number, column: spaces + 1, why: "tab in indentation" });
        }
        let indent = match indent {
            Some(indent) => indent,
            None if spaces > parent => {
                if widest_empty > spaces {
                    return Err(Refused { line: number, column: 1, why: "an empty line is indented past the block scalar" });
                }
                *indent.insert(spaces)
            }
            None => break,
        };
        if spaces < indent {
            break;
        }
        let text = &raw.text[indent..];
        if let Some((at, ch)) = text.char_indices().find(|&(_, ch)| is_control(ch)) {
            let why = if ch == '\u{feff}' { "unexpected byte order mark" } else { "raw control character" };
            return Err(Refused { line: number, column: indent + at + 1, why });
        }
        let indented = text.starts_with([' ', '\t']);
        match last {
            // Folding turns one break between two lines that are not indented farther into a space.
            Some((_, before)) if folded && !before && !indented => match empty {
                0 => out.push(' '),
                _ => push_breaks(&mut out, empty),
            },
            Some(_) => push_breaks(&mut out, empty + 1),
            None => push_breaks(&mut out, empty),
        }
        out.push_str(text);
        last = Some((raw.ended || blank, indented));
        empty = 0;
        used += 1;
    }
    match (chomping, last) {
        (Chomping::Clip, Some((true, _))) => out.push('\n'),
        (Chomping::Keep, Some((ended, _))) => push_breaks(&mut out, usize::from(ended) + empty),
        (Chomping::Keep, None) => push_breaks(&mut out, empty),
        _ => {}
    }
    Ok((out, used))
}

/// A character that a document may not hold raw. A byte order mark is allowed in quotes only.
fn is_control(ch: char) -> bool {
    matches!(ch, '\0'..='\u{8}' | '\u{a}'..='\u{1f}' | '\u{7f}'..='\u{84}' | '\u{86}'..='\u{9f}' | '\u{feff}' | '\u{fffe}' | '\u{ffff}')
}

fn push_breaks(out: &mut String, count: usize) {
    out.extend(std::iter::repeat_n('\n', count));
}
