# yaml

Reads a bounded, alias-free subset of YAML 1.2 and writes the same values as
flow documents. No I/O or dependency on another crate. This is not a full YAML
implementation.

Written by Fabian (Apache License 2.0). The repository's NOTICE says where it comes from.

```rust
let value = yaml::parse("server:\n  port: 8080\n  flags: [true, false]\n")?;
let saved = yaml::emit(&value)?;
assert_eq!(yaml::parse(&saved)?, value);
```

| Reads | Limits and choices |
|---|---|
| Indented mappings and sequences, including `- name: Ada` | Indent children with spaces, including compact block children after a dash. A list that is a key's value may also stand at the key's own indentation. |
| Block scalars, literal `\|` and folded `>`, with `-`, `+` and an indentation digit | The header follows a key or a dash on its line, not a line of its own or `---`. As YAML says, an empty line before the text may not be indented farther than the text. |
| Single-line flow mappings and sequences, including empty ones and a trailing comma | Mapping keys must be strings. Quote names that would otherwise read as numbers, booleans or null. A duplicate key is refused. |
| Plain, single-quoted and double-quoted scalars | Quoting keeps strings as strings. Plain scalars use [YAML 1.2.2 Core resolution](https://yaml.org/spec/1.2.2/#1032-tag-resolution): null, booleans, decimal/octal/hex `i64`, `f64`, or text. Numbers that overflow their representation are refused. |
| A single document with optional `---` and `...` marker lines, comments, LF and CRLF | Marker lines may have a comment but no value on the same line. A document with no value is `Null`. Errors report a 1-based line and UTF-8 byte column after any initial byte order mark. Elsewhere, a byte order mark is accepted only inside quotes. |

Anchors, aliases and explicit tags are refused; no expansion is attempted. The
reader does not support quoted, plain or flow values over several lines, directives,
streams of multiple documents, or complex and non-string keys. It accepts at most 1 MiB of source and up to 64
nested collections, including where indentation and flow syntax mix.

Where a text ends without a line break and the last line of a block scalar holds only spaces, the value has one line break fewer than the official YAML test suite expects (its cases JEF9/02 and L24T/01).

`emit` keeps map order, quotes strings, preserves integer versus float types,
and writes `\n` at the end. NaNs are written as `.nan`; they are not equal to
themselves. It refuses duplicate keys, excessive nesting and a document whose
emitted UTF-8, including escapes and the final LF, would exceed the reader's
size limit. Formatting and comments are not stored in `Value`.

This crate gives Rattle programs typed YAML values and a writer they can call
at runtime without Python. Repository checks still use
[`check_project_yaml.py`](../../docs/templates/project-yaml/check_project_yaml.py)
to read root YAML and project templates.
[`mistakes.py`](../../.github/scripts/mistakes.py) still reads the two maps
in `docs/project/MISTAKES.yaml` and sorts and merges their formatted entries.

```sh
stack/test.sh yaml
python3 -B stack/controls.py yaml
```

`Value`, `Refused` and `Unwritable` are `#[non_exhaustive]`: a later 0.1 version may add a case or a
field.

The crate is tested, not proved.
