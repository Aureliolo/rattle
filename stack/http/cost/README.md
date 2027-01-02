# How often the head reader's loops turn

`#[total]` says that a function ends, and not when. This page answers the question of [#1594](https://github.com/rattle-foundation/rattle/issues/1594): can a contract say that a reader turns its loops at most `c × length + d` times, through calls too, with today's tools?

**Yes, for the whole reader of a request head.** For each text and each limit on the number of fields:

| Function of [`src/head.rt`](../src/head.rt) | Turns and calls to itself, at most |
|---|---|
| `read(text, limit)` | `6 × length + 44 × limit + 5` |
| `cut(text, limit)` | `length` |
| `blank_line_from(text, from)` | `length - from` |

With `MAX_HEAD` (16,384 bytes) and `MAX_HEADERS` (100), that is at most 102,709 for `read`. So no head makes it scan its input again for each byte or for each field.

## How it is done

[`src/cost.rt`](src/cost.rt) is a twin of `head.rt`: the same text, with one more parameter `t: &mut Turns`, and `t.tick();` at the start of each loop and of each function that calls itself. Its clauses speak of `t` and of positions alone. What the reader reads is proved of `head.rt`, and nothing of that had to change.

`Turns` is a number that only the proofs see. It holds a `std::algebra::Half`, ghost state that `core` has already, so this needs no change of the logic. A counter of type `usize` would do too, but then each function needs a premise against its overflow.

No program uses the twin, so the server's code stays as it was. [`cost.py`](../cost.py) checks, as text, that it is `head.rt` with these marks, and that no loop and no recursion lacks one. `stack/test.sh` runs it. If you change `head.rt`, change the twin too.

The tactic proves all goals but two. Those are about a line that is pushed to `fields`, and need a lemma of two clauses each ([`proofs/Lib.antt`](proofs/Lib.antt)).

To check both:

```
python3 stack/http/cost.py
cd stack/http && bazel build //cost
```

## Where it stops

- **It counts turns, not seconds,** and nothing of the code that the compiler makes.
- **Nothing in the logic ties a tick to a turn.** A tick that is missing behind an upper bound is not refused by the proof. That is why `cost.py` looks for it, and it has to be trusted. A counter in the logic would end that, and needs an RFC.
- **A call of the library counts as nothing,** such as `Vec::push`, which may copy all fields when it grows, `first_chunk` or a slice.
- **The server around the reader isn't covered.** `parse_more` in [`server`](../../server/src/lib.rs) searches only the new bytes and the three before them, but that is plain Rust. So are `parse`'s other steps.
- **The bound isn't tight.** With a real counter, the most that eight heads of up to 16 KB needed was 2 turns a byte: 32,629 for one field with a value of 16,300 blanks, where the bound is 102,391.
- **A ghost argument can't depend on what a `&mut` parameter holds,** so `tick` takes the count out and calls `next`, which has it by value.

The other readers of this folder, `chunked` and `framing`, have no such bound yet.
