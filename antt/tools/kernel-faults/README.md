# kernel-faults

`run.py` plants faults in a copy of the kernel `antt-judge`, one awake at a time, and says which of them no test sees.
A verdict rests on that kernel. So a fault that lets something false through, and that nothing sees, is a test that is missing.

`tools/statement-faults` does the same for the elaborator, with faults that somebody chose.
Here the list comes from [cargo-mutants](https://mutants.rs/): an operator that becomes another, an arm of a `match` that is gone, a function that answers at once.

## How to run it

```
python3 tools/kernel-faults/run.py --tree . --work DIR --jobs 8 cof.rs
python3 tools/kernel-faults/run.py --tree . --work DIR 231 234 330
python3 tools/kernel-faults/run.py --self-test
```

A file is named from `kernels/judge/src`. A number is a fault's place in the list.
`DIR` must be empty or new, and lie outside the tree, which is only read.
The list needs `cargo-mutants` (27.1.0 was used). `--mutants LIST.json` takes one that `cargo mutants --list --json -p antt-judge` wrote before.
The build is `--offline`.

1. It copies the tree, and plants every fault of the files that are asked for, all at once. Each sleeps until the environment variable `ANTT_KERNEL_FAULT` names it, so one build serves every run. AnTT itself has no such switch.
2. It builds, and leaves out what rustc refuses. `DIR/left-out.json` has those with the reason.
3. It runs the tests with no fault awake. If one fails, the run ends there.
4. For each fault it runs the tests until one fails: those of `antt-judge`, then `fixture_gate` and `native_fixture_gate`. A test that takes too long or more than 3 GiB counts as failed, and so does one whose memory the system doesn't tell.
5. `DIR/faults.jsonl` has a row for each. The faults that nothing saw are printed, and then one last line:

```
KERNEL-FAULTS: found F, planted P, left out L; seen S, not seen N
```

## What it takes

Measured on one machine with 12 threads, in the runs that are written down in #1601: the build took some 3 minutes, a fault that was seen 5 to 20 seconds, and one that wasn't about 2 minutes, since it goes through every test.
With eight at a time `cof.rs` took a quarter of an hour.
At that rate the whole crate would take about half a day; nobody has run it. So it is made to be run on the files that change.

## How to read what is left

Most faults that nothing sees are no gap. In the run over `cof.rs` in #1601, 49 of 52 change what work costs, take another way to the same answer, or are the same program.
Three kinds are worth a look:

- **A check that is gone.** Look for a text that is wrong for that reason alone, and add it under `fixtures/reject`. Then run the fault's number again.
- **What is remembered goes by less.** The same text, once where it is right and once where it isn't.
- **A read that isn't noted.** The answer is the same, but it is kept too long.

If a text shows that the kernel as it is accepts something false, it goes to the Security tab and nowhere else.

## What it doesn't do

- It doesn't run the library gates, the surface gate or the tests of other crates, so some of what is left may be seen there.
- It knows only the faults of cargo-mutants: one place, one small change.
- It doesn't plant in `const` code, in the fields of a struct, or where a function gives back an `impl` type.
