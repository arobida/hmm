# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

@AGENTS.md

## Commands

```sh
blood check            # typecheck and ownership
blood test             # all tests
blood test -k greets   # tests whose name contains "greets"
blood lint             # lints (--fix to apply); run after check and test pass
blood run              # build and run the entry point
blood build            # compile the binary to ./hmm (gitignored)
blood show SYM         # source of a symbol (--callers lists its callers instead)
```

## Architecture

- `package.blood` is the manifest. Its `entry` is `hmm.main`, which is `main` in namespace `hmm` (`main.blood`). If you rename either one, update `entry`.
- Functions declare effects with `needs { ... }` and errors with `fails { ... }`. Keep logic in pure functions such as `greet`, and keep I/O in `main`. Tests can then call the logic without a provided effect.
- Tests are inline `test "name" { ... }` blocks next to the code.
