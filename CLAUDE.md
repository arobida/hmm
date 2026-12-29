# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

@AGENTS.md

## Commands

```sh
blood check                # typecheck and ownership
blood test                 # all unit tests
blood test -k "filters"    # tests whose name contains the text
blood lint                 # run after check and test pass; an unused `pub` item is a warning
blood build -o hmm --release            # build the binary (gitignored)
python3 tests/cli.py --binary ./hmm     # end-to-end command line tests
python3 tests/shell_hooks.py --binary ./hmm   # real zsh, bash and fish sessions in pseudo-terminals
python3 tests/picker.py --binary ./hmm --shard 0/12  # picker cases; run shards 0 to 11 in parallel, one alone takes minutes
python3 tests/mcp.py --binary ./hmm           # agent server over stdio
python3 tests/workflow.py --binary ./hmm      # workflows, hostile values and schedule files
python3 tests/screen.py                       # every way to leave the inline screen
python3 tests/quoting.py                      # quoted paths in real shells
(cd bench && blood check && blood test)       # the benchmark, its own package; see README.md
```

Run `hmm` by hand only with a temporary `HOME`, `HMM_DB` and `HMM_CONFIG`, so that it does not touch real history.

## Architecture

`docs/plan.md` is the plan: the Blood rules, the module layout, the phases and their results. Read it before you add a module.

- `hmm` replaces the Rust tool in `~/Dev/Apps/smcli` and runs beside it. It only reads smcli data.
- A command flows from a hook (`shell.blood`, text for each shell) to `hmm record` on stdin, through the pure rules in `record.blood`, to `store.blood`.
- `cli.blood` parses arguments into an enum and has no effects. `main.blood` is the only place that provides `std.sys.Host`, and it turns every expected error into a message.
- Every row passes `CaptureFilter` before it is stored, including imported rows. Secrets must never reach the database.
- `bsqlite.Database` is linear: close it on every path. Open the database only through `open_store`, which retries when it is busy. Open a source for import only with `bsqlite.Database.open`, because `open_rw` changes the file.
- Build test binaries as `./hmm`: the program finds its example data in `data/` beside itself.
