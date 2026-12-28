# Plan: move smcli to Blood

Move every current feature of `smcli` (Rust, about 42,500 lines with tests and scripts) to `hmm` (Blood), then add the new scope.

- **Side by side.** `hmm` has its own binary, config and database. It only reads smcli data. The Rust version keeps working until the switch in phase 9.
- **The Blood way.** Port behavior, not Rust structure.
- **Source of truth.** The smcli specs in `openspec/specs` (61 requirements, 118 scenarios) and its 442 Rust tests. The specs do not cover everything: `command-capture` has one requirement, so most capture rules must come from the code and tests.

Source checkout: `~/Dev/Apps/smcli` at `77894f2`. Paths below are relative to `crates/`.

## Blood rules for this project

1. Logic is pure. Only `main` provides `std.sys.Host`.
2. Functions declare effects (`needs`) and closed error sets (`fails`).
3. Unit tests provide `std.sys.MemFs` and a fixed clock. Real files, processes and terminals appear only in end-to-end tests.
4. Tests are inline or in a sibling `*_tests.blood`.
5. Use a Blood package before writing code. Each package gets only the capabilities it needs.
6. SQL values are always bound with `query_params` or `exec_params`.
7. `hmm` inserts commands at the prompt. It never runs one, except a workflow that the user starts or schedules.

## What was tested

Tested on 2026-12-28 with Blood 0.0.26, in a scratch package.

| Question | Result |
|---|---|
| Can `bsqlite` read the history? | Yes. One query on a copy of 22,838 commands gave the same row count as `sqlite3`. |
| Can several shells write at once? | Only with a retry. `Database.open_rw` fails with `Busy` before `set_busy_timeout` can apply. A bounded retry (5 ms, 500 tries) kept all rows in 12 of 12 trials with four writers. |
| Does `m2v-bd` load the smcli model? | Yes. `blink-shell` encodes one phrase in 17 ms, process start included. |
| Do `m2v_bd` v0.1.3 and `vicinity` v0.11.0 work as Git dependencies? | They lock together, and a small `vicinity` test passes. `m2v_bd` was not called as a library. `vicinity` needs an FFI grant for `blas.cblas`. |

Not tested: `tui`, `walk`, `watch`, `git`, `mcp`, and a read of the live smcli database during a write. The package index marks `git` and `mcp` as early.

## Replace the Rust dependencies

| Rust | Blood |
|---|---|
| `rusqlite` | `bsqlite` |
| `model2vec-rs` | `m2v_bd` |
| `taladb` (vector and text index) | Vectors in `bsqlite`, exact scan first; `vicinity` if the scan is too slow |
| `nucleo-matcher` | `fuzzy` |
| `ratatui`, `crossterm` | `tui`, `terminal` |
| `ignore` | `walk` |
| `notify` | `watch` |
| `fff-search` | `walk` + `watch` + `fuzzy`; content search needs new code (see decision D2) |
| `clap` | `cli` in std |
| `serde`, `serde_json` | `std.json` |
| `regex` | `regex` |
| `blake3` | `std.hash` |
| `uuid` | Small local function; no package was found |

## Interface: Evangelion UI, inline

Every `hmm` screen uses the Evangelion UI look from `termup` (`~/Dev/Projects/termup`), drawn inline under the prompt. No screen uses the alternate screen.

- **Look:** square panels, a titled head with a Japanese name, uppercase labels, and an amber fill for the selected row. State also shows as a shape or a word, because a terminal may have no colors.
- **Reuse from `termup`:** `Palette`, `exact_palette`, `terminal_palette`, `original_palette` and the motion helpers in `interactive.blood`; the glow in `post.blood`; the loading bars in `loading.blood`. Copy only what `hmm` needs into `theme`. Do not copy `Browser`, which is specific to package updates.
- **Background:** never paint it. Fill only the cursor row, tabs, plates and bands.
- **Motion:** one 500 ms beat, at most three flashes a second, ease out. Nothing moves when macOS is set to reduce motion.
- **Inline:** `termup` runs `tui` fullscreen. `hmm` sets `tui.RunConfig { alt_screen: false, inline_rows: N }`. On exit it erases its rows and leaves the scrollback intact.
- **Height:** the `termup` frame uses 7 rows before any list row. The inline frame needs a compact version: one head line, the list and one foot line. It drops borders first when the terminal is short.
- **Keyboard only:** `tui` turns the mouse off in inline mode, so every action needs a key.

## Target layout

One package. Split a file only when it becomes hard to read.

| Blood module | Replaces | Effects |
|---|---|---|
| `store` | `history.rs`, `entry.rs` | `Fs`, `Clock` |
| `record` | capture rules in `config.rs`, `request.rs` | none |
| `config` | `config.rs`, `paths.rs`, `passwd.rs` | `Fs`, `Env` |
| `parse` | `parse.rs`, `identifiers.rs`, `tokenizer.rs`, `shell_quoting.rs` | none |
| `import` | `import.rs` | `Fs` |
| `prune` | `prune.rs` | `Fs` |
| `rank` | `ranking.rs`, `suggestion_index.rs` | none |
| `context` | `context.rs`, `caller.rs`, `filesystem.rs`, `evidence.rs`, `test_candidates.rs`, `tests_discovery.rs` | `Fs`, `Env` |
| `embed` | `potion.rs`, `index.rs`, `corpus.rs` | `Fs` |
| `examples` | `commands.rs`, `tldr.rs`, `cheat.rs`, `command_source.rs` | `Fs` |
| `files` | `file_search.rs`, `native.rs`, `complete.rs` | `Fs` |
| `theme` | New: Evangelion UI palette, frame, motion and glow from `termup` | none |
| `picker` | `picker.rs`, `menu.rs`, `highlight.rs` | terminal |
| `shell` | `shell_integration.rs`, `initialize.rs` | none; returns text |
| `service` | `service.rs`, `service_protocol.rs`, `service_client.rs`, `unix_socket.rs`, `service_location.rs`, `context_cache.rs` | only if D1 says yes |
| `main` | `cli/*.rs`, `main.rs`, `setup.rs` | provides `Host` |

`time.rs` is replaced by `std.time` where the output format matches.

## Phases

Every phase ends with `blood check`, `blood test` and `blood lint` passing, and with its scenarios ported as tests.

### Phase 0: prove the unknowns

| Task | Done when |
|---|---|
| 0.1 Inline picker probe with `tui` and the `termup` palette | It draws below the prompt in zsh with `alt_screen: false`, reads keys from the terminal while stdout is captured, and restores the terminal on exit |
| 0.2 Read the live smcli database while smcli writes | Row counts are consistent, and `sqlite3` reports the source intact |
| 0.3 Measure `walk` + `fuzzy` on a large repository and on `~` | Times are written in this file |
| 0.4 Record the smcli baseline | Latency for record, search, suggest and picker start, from `scripts/bench-baseline.py` |
| 0.5 Encode from `hmm` with `m2v_bd` as a library | Vectors match the `m2v_bd` binary for ten phrases |

If 0.1 fails, stop and choose another terminal approach before phase 5.

### Phase 1: capture

| Task | Done when |
|---|---|
| 1.1 `store`: schema, versioned migration, open with retry | A test with four writer processes loses no rows |
| 1.2 `config`: XDG paths, filters, key choices | All live fields load; bad regexes give a clear error |
| 1.3 `record`: leading space, secrets, `historyFilter`, `cwdFilter`, pipeline status, alias expansion | The smcli capture tests pass as Blood tests |
| 1.4 `shell-init zsh`, then `bash`, then `fish` | A `pty` test in each shell records command, directory, exit code and duration |
| 1.5 `import` from smcli, legacy JSONL and Atuin, with `--replace` | Counts match, a second import adds nothing, sources stay unchanged |
| 1.6 `prune --dry-run` and `history --json` | Output matches smcli on the same copy of the data |

Bash needs the most care: it has three hook modes (bash-preexec, PS0 and the DEBUG trap).

### Phase 2: search and suggestions

| Task | Done when |
|---|---|
| 2.1 `parse`: programs, subcommands, flags, quoting | The smcli parser cases pass |
| 2.2 `search` with all exact filters and `--json` | Same result set as smcli for a fixed query list |
| 2.3 `rank`: frequency, recency, directory, exit status | The scenarios in `history-search-ranking` pass |
| 2.4 `context`: repository, worktree, branch, status, manifests | The scenarios in `project-index-signals` pass |
| 2.5 Signals: project, transition, selection, script, hint, path, files, alias | Each signal can be switched off, and has a test |
| 2.6 `suggest` | The scenarios in `shell-context-signals` pass |

### Phase 3: semantic search

| Task | Done when |
|---|---|
| 3.1 `embed`: load the model, encode, store vectors with a model ID | Another model never reuses old vectors |
| 3.2 Exact vector scan combined with keyword rank | The scenarios in `semantic-search` and the cases in `smcli-search/tests/ranking.rs` pass |
| 3.3 Incremental sync, `reindex`, `indexes --prune`, `health` | A new command is found by search without a full reindex |
| 3.4 Keyword fallback when no model is available | Search still works and says why |

### Phase 4: natural-language completion

Extends the current `@@` feature.

| Task | Done when |
|---|---|
| 4.1 `examples`: load the tldr and cheat data (33,990 lines) with their licenses | Entry counts match smcli |
| 4.2 Rank examples for one program or all installed programs | The scenarios in `command-completion-index` pass |
| 4.3 Search the user's own history in the same query | Results show their source: history, tldr or cheat |
| 4.4 Natural-language search over flags and subcommands | "undo last commit keep changes" offers `git reset --soft` |
| 4.5 Insert at the prompt with placeholders | The command is inserted in all three shells and is not run |

### Phase 5: picker

| Task | Done when |
|---|---|
| 5.0 `theme`: compact inline Evangelion frame from `termup` | Frame tests pass at 80x24 and 40x12, with exact colors, terminal colors and `NO_COLOR` |
| 5.1 History picker, inline | Selection is inserted; Esc leaves the prompt and the scrollback unchanged |
| 5.2 Suggestions, semantic search on Tab, tldr mode | All mode switches work |
| 5.3 Key bindings and the `init` key choice | The scenarios in `picker-hotkeys` pass; keys bound by other tools are kept |
| 5.4 Highlighting, alias display, `LS_COLORS` | Checked in light and dark terminals; `LS_COLORS` never hides the amber selection |
| 5.5 Command menu for `hmm` with no arguments | Returns the same arguments as the normal CLI |

### Phase 6: files and content search

| Task | Done when |
|---|---|
| 6.1 `files`: scope, directory or file mode, `ignoreFile` | The scenarios in `file-picker-scope` pass |
| 6.2 `@` path completion and Ctrl-E path editing | The scenarios in `path-completion` pass |
| 6.3 Content search (Ctrl-G) | Results match `rg` on a fixture repository |
| 6.4 Search from `~`, breadth first | Covers the open smcli change `home-file-search` |

### Phase 7: agents and workflows

| Task | Done when |
|---|---|
| 7.1 MCP server with read-only tools: search, suggest, context | An MCP client lists and calls each tool |
| 7.2 Filter agent output | Secrets and filtered directories never appear, including rows stored before the filter |
| 7.3 Save a workflow from history, with parameters | Parameters are quoted for the target shell |
| 7.4 Chain steps | A failed step stops the chain and reports its exit code |
| 7.5 Schedule a workflow | Only the user can create one, and each run is logged |

### Phase 8: terminal workspace

Inline app on the phase 5 picker and `theme`, with more rows than the picker. Views in order: projects, sessions, files, Git. Each view ships alone. Write a short design with key bindings before the first view.

### Phase 9: switch

| Task | Done when |
|---|---|
| 9.1 Install and uninstall scripts, third-party notices | A clean account can install, use and remove `hmm` |
| 9.2 Linux build | The end-to-end tests pass on Linux |
| 9.3 Compare with the baseline from 0.4 | No interactive action is noticeably slower |
| 9.4 Use both tools for two weeks | Daily counts of captured commands match |
| 9.5 Final import, then disable the smcli hooks | The user approves this step; the smcli database is kept |

## Decisions

| ID | Question | Default | Decide |
|---|---|---|---|
| D1 | Is a background service needed? smcli uses one for warm suggestions, the loaded model and live file indexes. | No service | After phase 3, and again after 6.1, from measured latency |
| D2 | How does content search work without `fff`? | Scan with `walk`; call an installed `rg` if the scan is too slow | After 0.3 |
| D3 | Is an approximate vector index needed? | No, exact scan | After 3.2 |
| D4 | Does workflow scheduling use the OS scheduler or an `hmm` process? | OS scheduler | Before 7.5 |

## Left out on purpose

- Fullscreen mode (`at_completion_inline: false` in smcli). Every `hmm` screen is inline.
- Old config fields that Rust does not use: `builtin`, `ollama_model`, `ollama_dimension`.
- Migration of old smcli database locations. Import reads the current database.
- The Python data generators. Reuse their output files.
- Sync between machines. It was not selected.

## Risks

| Risk | Response |
|---|---|
| Blood is pre-alpha and promises no compatibility before 1.0 | Pin the toolchain and lock dependencies. Upgrade in a separate commit with all tests. |
| `m2v-bd` pins Blood 0.0.25 in its workspace, and `hmm` uses 0.0.26 | Raise the pin and tag a release before phase 3 |
| `bsqlite` is newer than SQLite and less proven | Run `sqlite3` integrity checks in end-to-end tests. Keep the smcli database. |
| A slow hook delays every prompt | Measure `record` in phase 1 and compare it with 0.4 |
| Two history tools bind the same keys | `hmm` binds no keys by default until phase 9 |

## How to run the work

- Order: 0, 1, 2, 3, then 4 and 5, then 6, 7, 8, 9. Tasks 4.1 to 4.4 do not need the picker. Task 4.5 needs 5.1.
- Give each task to a subagent on a small model, with its row, the source files and the matching spec.
- The main session reviews the change, runs the tests itself, and only then starts a dependent task.
