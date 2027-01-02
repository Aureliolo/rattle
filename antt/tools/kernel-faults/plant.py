# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Writes every mutant of a file into it at once, each asleep until `fault::on(N)` is true.

`cargo mutants --list --json` says which text becomes which. It gives the place of an operator and not of its operands, so
this reads Rust's tokens and finds them by precedence. What it can't place it leaves out and counts. A wrong guess either
doesn't compile, and is then left out too (`drop` below), or changes the program with every fault asleep, which the run
of the tests with no fault shows.

Standard library only."""
import re

TOKEN = re.compile(r"""
    (?P<skip>\s+|//[^\n]*)
  | (?P<block>/\*)
  | (?P<str>b?c?r(?P<h>\#*)".*?"(?P=h)|b?c?"(?:\\.|[^"\\])*")
  | (?P<char>b?'(?:\\(?:x[0-9a-fA-F]{2}|u\{[^}]*\}|.)|[^'\\])')
  | (?P<life>'[A-Za-z_]\w*)
  | (?P<num>\d[\w]*(?:\.\d[\w]*)?)
  | (?P<id>(?:r\#)?[A-Za-z_]\w*)
  | (?P<op><<=|>>=|\.\.\.|\.\.=|::|->|=>|==|!=|<=|>=|&&|\|\||<<|>>|\+=|-=|\*=|/=|%=|\^=|&=|\|=|\.\.|[-+*/%^!&|=<>@.,;:\#$?~()\[\]{}])
""", re.X | re.S)
PREC = {"*": 11, "/": 11, "%": 11, "+": 10, "-": 10, "<<": 9, ">>": 9, "&": 8, "^": 7, "|": 6,
        "==": 5, "!=": 5, "<": 5, ">": 5, "<=": 5, ">=": 5, "&&": 4, "||": 3, "..": 2, "..=": 2}
ASSIGN = {"=", "+=", "-=", "*=", "/=", "%=", "^=", "&=", "|=", "<<=", ">>="}
STOP = {",", ";", "=>", ":", "@", "#"} | ASSIGN
WORDS = {"return", "if", "while", "match", "in", "let", "else", "break", "move", "loop", "for", "unsafe", "fn", "const",
         "static", "where", "impl", "pub", "struct", "enum", "ref", "mut", "continue"}
OPEN, CLOSE = {"(": ")", "[": "]", "{": "}"}, {")", "]", "}"}


class Token:
    __slots__ = ("kind", "text", "start", "end", "pair", "closure", "unary")

    def __init__(self, kind, text, start, end):
        self.kind, self.text, self.start, self.end = kind, text, start, end
        self.pair, self.closure, self.unary = None, False, False


def tokens(src):
    out, at = [], 0
    while at < len(src):
        m = TOKEN.match(src, at)
        if not m:
            raise ValueError(f"no token at byte {at}: {src[at:at + 20]!r}")
        if m.lastgroup == "block" or m.group("block"):
            depth, at = 1, m.end()
            while depth:
                n = re.compile(r"/\*|\*/").search(src, at)
                depth += 1 if n[0] == "/*" else -1
                at = n.end()
            continue
        kind = next(k for k in ("skip", "str", "char", "life", "num", "id", "op") if m.group(k))
        if kind != "skip":
            out.append(Token(kind, m[0], m.start(), m.end()))
        at = m.end()
    stack = []
    for i, t in enumerate(out):
        if t.text in OPEN and t.kind == "op":
            stack.append(i)
        elif t.text in CLOSE and t.kind == "op":
            j = stack.pop()
            t.pair, out[j].pair = j, i
    # `::<..>` is a bracket too
    for i, t in enumerate(out):
        if t.text == "::" and i + 1 < len(out) and out[i + 1].text == "<":
            depth, j = 0, i + 1
            while True:
                x = out[j].text
                depth += {"<": 1, "<<": 2, ">": -1, ">>": -2}.get(x, 0)
                if depth <= 0:
                    break
                j += 1
            out[i + 1].pair, out[j].pair = j, i + 1
    before = lambda i: i == 0 or (out[i - 1].kind == "op" and out[i - 1].text not in CLOSE | {"?"} and out[i - 1].pair is None) \
        or out[i - 1].text in OPEN or (out[i - 1].kind == "id" and out[i - 1].text in WORDS)
    i = 0
    while i < len(out):
        t = out[i]
        if t.text in ("|", "||") and before(i) and not (i and out[i - 1].text == "|" and not out[i - 1].closure):
            t.closure = True
            if t.text == "|":
                j = i + 1
                while out[j].text != "|":
                    j = out[j].pair + 1 if out[j].text in OPEN else j + 1
                out[j].closure = True
                i = j
        elif t.text in ("-", "*", "&", "!", "&&") and (before(i) or t.text == "!"):
            t.unary = True
        i += 1
    return out


def left(toks, op, prec):
    """The first token of the operand that ends before token `op`, or None."""
    i = op - 1
    first = None
    while i >= 0:
        t = toks[i]
        if t.pair is not None and t.pair < i:
            if t.text == "}" and first is not None and toks[first].text not in (".", "?"):
                break
            first = i = t.pair
            i -= 1
            continue
        if t.text in OPEN or t.closure or t.kind == "op" and t.text in STOP or t.kind == "id" and t.text in WORDS:
            break
        if t.kind == "op" and not t.unary and t.text in PREC and PREC[t.text] < prec:
            break
        first = i
        i -= 1
    return first


def in_condition(toks, i):
    """Whether token `i` stands in the head of an `if`, a `while`, a `match` or a `for`, where `X { .. }` is no struct."""
    i -= 1
    while i >= 0:
        t = toks[i]
        if t.kind == "id" and t.text in ("if", "while", "match", "for"):
            return True
        if t.text in OPEN or t.text in (";", "=>", ",") or t.text == "}" and toks[i + 1].text != "=":
            return False
        i = t.pair - 1 if t.pair is not None and t.pair < i else i - 1
    return False


def right(toks, op, prec):
    """The last token of the operand that starts after token `op`, or None."""
    condition = in_condition(toks, op)
    i, last = op + 1, None
    while i < len(toks) and toks[i].unary:
        i += 1
    if i < len(toks) and (toks[i].closure or toks[i].kind == "id" and toks[i].text in WORDS):
        return None
    while i < len(toks):
        t = toks[i]
        if t.text == "{" and t.pair is not None:
            named = last is not None and toks[last].kind == "id" and toks[last].text[0].isupper()
            if condition or not named or toks[t.pair + 1].text not in (")", ",", ";", ".", "}"):
                break
        if t.pair is not None and t.pair > i:
            last = t.pair
            i = last + 1
            continue
        if t.text in CLOSE or t.kind == "op" and (t.text in STOP or t.closure) or t.kind == "id" and t.text in WORDS:
            break
        if t.kind == "op" and not t.unary and t.text in PREC and PREC[t.text] <= prec:
            break
        last = i
        i += 1
    return last


def offsets(src):
    lines = [0]
    for m in re.finditer("\n", src):
        lines.append(m.end())
    return lambda p: lines[p["line"] - 1] + p["column"] - 1


def nodes(src, mutants):
    """[(start, end, kind, data)], and the mutants that have none. `mutants` is {N: a mutant of cargo-mutants}."""
    toks, at, lost = tokens(src), offsets(src), {}
    by_start = {t.start: i for i, t in enumerate(toks)}
    ops, guards, arms, nots, bodies = {}, {}, {}, {}, {}
    for n, m in mutants.items():
        start, end, genre, new = at(m["span"]["start"]), at(m["span"]["end"]), m["genre"], m["replacement"]
        i = by_start.get(start)
        if genre == "BinaryOperator" and i is not None and toks[i].text == src[start:end]:
            old = toks[i].text
            sets = old in ASSIGN
            if sets:
                a = left(toks, i, 0)
                j, b = i + 1, None
                while j < len(toks) and toks[j].text not in CLOSE | {",", ";"}:
                    b = toks[j].pair if toks[j].pair is not None else j
                    j = b + 1
            else:
                # Only the operator changes, so `a - 2 * b` becomes `a - 2 + b`: what it is then part of begins at `a`.
                weaker = min(PREC[old], PREC[new])
                a, b = left(toks, i, weaker), right(toks, i, weaker)
            if a is None or b is None:
                lost[n] = "operands"
                continue
            ops.setdefault((toks[a].start, toks[b].end, sets), []).append((n, start, end, new))
        elif genre == "UnaryOperator" and i is not None:
            b = right(toks, i, 12)
            if b is None:
                lost[n] = "operand"
                continue
            nots.setdefault((start, toks[b].end, end), []).append((n, new))
        elif genre == "MatchArmGuard":
            guards.setdefault((start, end), []).append((n, new))
        elif genre == "MatchArm" and i is not None:
            j, guard = i, None
            while toks[j].text != "=>":
                if toks[j].text == "if":
                    guard = j + 1
                j = toks[j].pair + 1 if toks[j].text in OPEN else j + 1
            if guard and toks[guard].text == "let":
                lost[n] = "a guard with let"
            else:
                arms[n] = (toks[guard].start, toks[j - 1].end) if guard else (toks[j].start,) * 2
        elif genre == "FnValue" and "impl " in ((m["function"] or {}).get("return_type") or ""):
            lost[n] = "one type for all that it returns"
        elif genre == "FnValue":
            bodies.setdefault(start, []).append((n, new))
        else:
            lost[n] = genre
    out = [(a, b, "op", (sets, l)) for (a, b, sets), l in ops.items()]
    out += [(a, b, "not", (e, l)) for (a, b, e), l in nots.items()]
    with_arm = {}
    for n, (a, b) in arms.items():
        if a == b:
            out.append((a, a, "arm", n))
        else:
            with_arm[a, b] = n
    for span in set(guards) | set(with_arm):
        out.append((*span, "guard", (guards.get(span, []), with_arm.get(span))))
    out += [(a, a, "body", l) for a, l in bodies.items()]
    return out, lost


def planted(src, mutants, on="crate::fault::on"):
    """The text with every mutant asleep in it, and {N: why not} for those that are not."""
    every, lost = nodes(src, mutants)
    # What goes before a body comes first; of two nodes over one text the guard is the outer one.
    every.sort(key=lambda n: (n[0], n[0] != n[1], -n[1], n[2] != "guard"))

    def ids(l):
        return ",".join(str(n) for n, _ in l)

    def render(a, b, inside):
        out, at = [], a
        k = 0
        while k < len(inside):
            n = inside[k]
            k += 1
            sub = []
            while k < len(inside) and inside[k][0] < n[1]:
                if inside[k][1] > n[1]:
                    raise ValueError(f"mutants cross at {n[:3]} and {inside[k][:3]}")
                sub.append(inside[k])
                k += 1
            out.append(src[at:n[0]])
            out.append(one(n, sub))
            at = n[1]
        out.append(src[at:b])
        return "".join(out)

    def part(a, b, sub):
        return render(a, b, [s for s in sub if a <= s[0] and s[1] <= b and (s[0] < b or a == b)])

    def one(n, sub):
        a, b, kind, data = n
        if kind == "op":
            sets, l = data
            end, wrap = (";", "{%s}") if sets else ("", "(%s)")
            text = ""
            # One fault is awake at a time, so with this one the others needn't stand in the text.
            for n, s, e, new in l:
                x = src[a:s]
                if " as " in x and new in ("<", "<<"):  # `a as usize < b` would begin a list of types
                    x = f"({x})"
                text += f"if {on}({n}) {{{x}{new}{src[e:b]}{end}}} else "
            return f"/*<{','.join(str(n) for n, *_ in l)}*/" + wrap % f"{text}{{{render(a, b, sub)}{end}}}" + "/*>*/"
        if kind == "not":
            e, l = data
            x = part(e, b, sub)
            return f"/*<{ids(l)}*/(if {on}({l[0][0]}) {{{x}}} else {{{src[a:e]}{x}}})/*>*/"
        if kind == "guard":
            l, arm = data
            text = f"({part(a, b, sub)})"
            for n, new in l:
                text = f"({on}({n}) || {text})" if new == "true" else f"(!{on}({n}) && {text})"
            if arm is not None:
                text = f"(!{on}({arm}) && {text})"
            return f"/*<{ids(l + ([(arm, '')] if arm is not None else []))}*/{text}/*>*/"
        if kind == "arm":
            return f"/*<{data}*/if !{on}({data}) /*>*/"
        return "".join(f"/*<{n}*/if {on}({n}) {{ return {new}; }}/*>*/" for n, new in data)

    text = render(0, len(src), every)
    there = {int(n) for n in re.findall(re.escape(on) + r"\((\d+)\)", text)}
    if missing := set(mutants) - there - set(lost):
        raise ValueError(f"neither planted nor counted as left out: {sorted(missing)}")
    return text, lost


def blamed(text, at):
    """The mutants whose text stands around byte `at` of a planted text, the closest ones."""
    stack = []
    for m in re.finditer(r"/\*<([\d,]+)\*/|/\*>\*/", text):
        if m.start() >= at:
            break
        if m[1]:
            stack.append([int(n) for n in m[1].split(",")])
        else:
            stack.pop()
    return stack[-1] if stack else []


def arms_after(text, at):
    """The mutants that delete an arm of the match whose head ends at `at`: without one of them it isn't exhaustive."""
    toks = tokens(text)
    brace = next(i for i, t in enumerate(toks) if t.start >= at and t.text == "{" and t.pair)
    out, k = [], brace + 1
    found = {m.start(): int(m[1]) for m in re.finditer(r"/\*<(\d+)\*/if !", text)}
    while k < toks[brace].pair:
        t = toks[k]
        before = toks[k - 1].end
        out += [n for s, n in found.items() if before <= s < t.start]
        k = t.pair + 1 if t.pair and t.pair > k else k + 1
    return out
