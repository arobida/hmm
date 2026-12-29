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
| Do `m2v_bd` v0.1.3 and `vicinity` v0.11.0 work as Git dependencies? | Yes. `vicinity` is no longer planned; see the search method. |

Not tested: `watch`, `git` and `mcp`. The package index marks `git` and `mcp` as early.

### Phase 0 results

- **0.1 Inline picker: works.** Tested in a pseudo-terminal under `x=$(...)` in zsh at 80x24 and 40x12. The value, exit code, terminal settings and scrollback are correct, and the alternate screen is never used.
  - `tui.open_host` only uses file descriptors 0 and 1. Open `/dev/tty` and call `terminal.host_open_fds(fd, fd, terminal.HostOptions { inline: N, .. })`.
  - `Host.close` leaves the inline rows on screen. Read `host.inline_rows()` before the close, then erase that many rows.
  - Set `tui.Theme { depth }`; the default theme paints a background.
  - Not tested: resize, SIGTERM, terminals with fewer rows than the picker.
- **0.2 Read during writes: works.** 1,800 reads during about 4,000 inserts: no count went backwards, no error. Import must use `bsqlite.Database.open`. `open_rw` checkpoints the source and removes its `-wal` file.
- **0.3 File walk.** `walk` lists a 308-path project in 2 ms and `~/Dev` (151,180 paths) in 1.9 s. The first 200,000 entries of `~` take 3 to 3.6 s. `fuzzy` matches 151,180 paths in 13 ms. So the picker must draw results while the walk runs. `rg` searches the two sample repositories in 20 to 26 ms.
- **0.4 smcli baseline.** 10,000 synthetic rows, 20 samples, service off, median (p95) in ms:

  | record | suggest | search | picker start | zsh hook, async | bash hook, async |
  |---|---|---|---|---|---|
  | 9.8 (13.8) | 20.8 (21.7) | 45.1 (47.1) | 54.9 (64.9) | 1.8 (3.4) | 7.0 (7.3) |

  Search here is keyword matching, because smcli needs its service for semantic search.
- **0.5 `m2v_bd` as a library: works.** Ten phrases match the binary exactly. The model loads in 15 to 46 ms, and a phrase then encodes in microseconds.

## Replace the Rust dependencies

| Rust | Blood |
|---|---|
| `rusqlite` | `bsqlite` |
| `model2vec-rs` | `m2v_bd` |
| `taladb` (vector and text index) | The `themble` search method: exact scan of cached vectors, no vector database |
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

## Search method: the same as themble

`hmm` replaces `taladb` with the method in `~/Dev/Projects/mini-ai/themble` (`search.blood`, `search_rank.blood`, `index.blood`, `models.blood`).

1. **Two retrievers, both from `m2v_bd`.** Dense vectors with `blink-shell` (cosine), and learned sparse vectors with `minishlab/shimmer` (dot product). `themble` uses `blink-code-16M-int8` as its dense model; `hmm` keeps the shell model.
2. **Exact scan** over all unique commands. There is no approximate index and no database for vectors.
3. **Cache by content hash**, one cache per model. Only new text is encoded.
4. **Fusion** with Reciprocal Rank Fusion. Literal queries such as `git reset --soft` give the sparse list more weight.
5. **Rerank** with shell signals (directory, recency, exit code, project) in place of the code signals in `themble`.

Copy the parts that are needed. `themble` is not a dependency, because it brings tree-sitter and its grammars.

`shimmer` is downloaded once with `curl` unless it is already in the `m2v-bd` cache. Without it, search uses the dense model and keywords.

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

#### Phase 1 results

- All tasks are done. 42 Blood tests, 12 command line tests and the shell tests (zsh, bash 3.2, bash 5.3 with PS0 and with bash-preexec, fish) pass.
- Import copied all 22,838 smcli commands. A second import added none.
- `record` takes 25 ms (median), against 9.8 ms for smcli. 16 ms of that is the `bsqlite` checkpoint when the last connection closes; with another connection open it takes 9.3 ms. `bsqlite` has no public way to skip it. The hook runs in the background, so the prompt does not wait.
- The bash hook keeps a leading space, so private commands stay out of history. smcli loses it.
- Limits: on bash 3.2, `hmm` and smcli cannot both capture. The account name lookup is macOS and BSD only, so task 9.2 must replace it.
- For later phases: `save_config`, `cache_dir` and `resolve_config_path` were removed until a command needs them. A new `save_config` must write through a symlinked config file.

### Phase 2: search and suggestions

| Task | Done when |
|---|---|
| 2.1 `parse`: programs, subcommands, flags, quoting | The smcli parser cases pass |
| 2.2 `search` with all exact filters and `--json` | Same result set as smcli for a fixed query list |
| 2.3 `rank`: frequency, recency, directory, exit status | The scenarios in `history-search-ranking` pass |
| 2.4 `context`: repository, worktree, branch, status, manifests | The scenarios in `project-index-signals` pass |
| 2.5 Signals: project, transition, selection, script, hint, path, files, alias | Each signal can be switched off, and has a test |
| 2.6 `suggest` | The scenarios in `shell-context-signals` pass |

#### Phase 2 results so far

- Done: 2.1, 2.3, 2.4, 2.5, 2.6, and 3.1 from phase 3. Open: 2.2 (`search`).
- The parser gives the same result as smcli for 22,838 real commands. The context output matches smcli in ten test repositories.
- `suggest` agrees with smcli on 150 of 150 cases with the `path` and `files` signals off. With them on, 147 of 150 first results agree, because smcli uses those signals only in its service.
- `suggest` takes 16.6 ms with a prefix and 26.6 ms without at 10,000 rows (smcli 12.2 and 22.0). With all 22,838 real rows it takes 56 and 82 ms (smcli 80 and 94).
- `prune` also removes refused text from the learned picks.
- Vector cache: 7,778 unique commands index in 0.27 s; a query over 25,000 takes about 15 ms, plus 23 to 33 ms to load a model.
- Relevance is weak so far: 3 of 5 plain-English questions gave poor results. Tasks 3.2 and 2.2 must meet the smcli benchmark in `smcli-search/tests/ranking.rs`.

### Phase 3: semantic search

| Task | Done when |
|---|---|
| 3.1 `embed`: load both models, encode, cache rows by content hash and model | Another model never reuses old vectors; unchanged commands are not encoded again |
| 3.2 Dense and sparse scans, rank fusion, shell rerank | The scenarios in `semantic-search` and the cases in `smcli-search/tests/ranking.rs` pass |
| 3.3 Incremental sync, `reindex`, `indexes --prune`, `health` | A new command is found by search without a full reindex |
| 3.4 Keyword fallback when no model is available | Search still works and says why |

#### Phase 3 results so far

- `search`, `reindex`, `indexes` and `health` work. The result sets match smcli on 10 filter-only queries.
- Benchmark from `ranking.rs`, as MRR / top 1 / top 3:

  | Cohort | Fused | Dense only | Sparse only | smcli mark |
  |---|---|---|---|---|
  | reproduction | .883 / .80 / 1 | .950 / .90 / 1 | .875 / .80 / .90 | .875 / .80 / .90 |
  | tuning | 1 / 1 / 1 | 1 / 1 / 1 | 1 / 1 / 1 | .833 / .80 / .90 |
  | project-config | 1 / 1 / 1 | 1 / 1 / 1 | 1 / 1 / 1 | 1 / 1 / 1 |
  | held-out, run once | .926 / .889 / 1 | 1 / 1 / 1 | .926 / .889 / 1 | .815 / .778 / .889 |
  | adversarial | .842 / .80 / .90 | .950 / .95 / .95 | .725 / .70 / .75 | none |

- **Missed:** one held-out check. `git stash` and `make lint` reach rank 2 for a query where they must not appear near the top. It was not tuned away.
- **Missed:** speed. A cached query takes about 110 ms on the real history (smcli without its service: 45 ms at 10,000 rows, keywords only). The database query is 10 ms of that.
- The sparse model never beats the dense model alone here, and it adds 15 to 35 ms. See decision D5.

### Phase 4: natural-language completion

Extends the current `@@` feature.

| Task | Done when |
|---|---|
| 4.1 `examples`: load the tldr and cheat data (33,990 lines) with their licenses | Entry counts match smcli |
| 4.2 Rank examples for one program or all installed programs | The scenarios in `command-completion-index` pass |
| 4.3 Search the user's own history in the same query | Results show their source: history, tldr or cheat |
| 4.4 Natural-language search over flags and subcommands | "undo last commit keep changes" offers `git reset --soft`, also when `git` is given, although tldr keeps it on the page `git-reset`. The 50 evaluation questions are measured against all 25,285 macOS entries; the smcli test ranks only 50 entries, and `hmm` scores 50 of 50 there |
| 4.5 Insert at the prompt with placeholders | The command is inserted in all three shells and is not run |

#### Phase 4 results so far

- `@@` works in zsh, bash 5.3 and fish. A chosen example is inserted, never run, and the cursor goes to the first placeholder. bash 3.2 has no `@@` and no picker keys, as in smcli.
- **Weak:** ranking over all 25,285 examples. Of the 50 evaluation questions, 12 have the exact expected template in the top 3 without a program, and 19 with the program given. Only 30 of the 50 templates exist in the data, so 30 is the most that this strict test can give.
- Task 4.6 (new): show descriptions in the examples list, leave out entries that are not shell commands (such as editor keystrokes), show history rows only when they match well, and improve the ranking. Tune on half of the questions and measure on the other half.

Task 4.6 changed the ranking. The correct entries for each question were written down first (`examples_gold_tests.blood`). Half of the questions tuned the ranking; the other half (23 with an answer) was measured at the end. Dense model, top 1 / top 3 / MRR:

| Scope | Test half, before | Test half, after |
|---|---|---|
| All programs | 4 / 10 / .32 | 7 / 13 / .46 |
| Program given | 14 / 18 / .68 | 18 / 20 / .85 |

- The gains came from embedding the program, description and command together, and from giving subcommand pages their right program.
- 384 entries that are not shell commands were removed. In a sample of 50, one was removed by mistake.
- The limit for history rows was chosen after the test half was seen, so it has no independent measurement.

### Phase 5: picker

| Task | Done when |
|---|---|
| 5.0 `theme`: compact inline Evangelion frame from `termup` | Frame tests pass at 80x24 and 40x12, with exact colors, terminal colors and `NO_COLOR` |
| 5.0b Insertion safety: port `insertable` and `insertable_name` from `shell_quoting.rs` | A path is never inserted inside an open quote, a here-document, a backtick or arithmetic, where it could run code. The Rust cases pass, and real shells confirm them |
| 5.1 History picker, inline | Selection is inserted; Esc leaves the prompt and the scrollback unchanged |
| 5.2 Suggestions, semantic search on Tab, tldr mode | All mode switches work |
| 5.3 Key bindings and the `init` key choice | The scenarios in `picker-hotkeys` pass; keys bound by other tools are kept |
| 5.4 Highlighting, alias display, `LS_COLORS` | Checked in light and dark terminals; `LS_COLORS` never hides the amber selection |
| 5.5 Command menu for `hmm` with no arguments | Returns the same arguments as the normal CLI |

#### Phase 5 results so far

- 5.0 to 5.3 are done: 51 picker cases pass in real shells. The first frame takes 22 ms with 22,838 rows (smcli: 55 ms). Search by meaning takes 119 ms the first time and 83 ms after that.
- All keys are off by default. `hmm init --keys` turns them on, and keys that another tool bound are kept.
- 5.4 and 5.5 are done: command colors, `LS_COLORS` for file rows when switched on, and the menu for `hmm` alone. 108 picker cases pass.

### Phase 6: files and content search

| Task | Done when |
|---|---|
| 6.1 `files`: scope, directory or file mode, `ignoreFile`, results shown while the walk runs | The scenarios in `file-picker-scope` pass |
| 6.2 `@` path completion and Ctrl-E path editing | The scenarios in `path-completion` pass |
| 6.3 Content search (Ctrl-G) | Results match `rg` on a fixture repository |
| 6.4 Search from `~`, breadth first | Covers the open smcli change `home-file-search` |

#### Phase 6 results so far

- The engine for files, `@` completion and content search is done. The first results of `~/Dev` appear in 10 ms, a full listing takes 2.3 s, and ranking 150,000 paths takes 2 to 14 ms.
- The files and content screens, Ctrl-T, Ctrl-G, Ctrl-E and `@` completion are done. The first rows of a 50,000-file tree appear in 16 to 63 ms, depending on the shell.
- `rg` runs in batches of 256 files, and a search stops between batches.
- Differences: content search is literal, and the `fff` query filters (`*.rs`, `!x`, `git:`) are missing. Names that are not UTF-8 are not offered.

### Phase 7: agents and workflows

| Task | Done when |
|---|---|
| 7.1 MCP server with read-only tools: search, suggest, context | An MCP client lists and calls each tool |
| 7.2 Filter agent output | Secrets and filtered directories never appear, including rows stored before the filter |
| 7.3 Save a workflow from history, with parameters | Parameters are quoted for the target shell |
| 7.4 Chain steps | A failed step stops the chain and reports its exit code |
| 7.5 Schedule a workflow | Only the user can create one, and each run is logged |

#### Phase 7 results

- `hmm mcp` and `hmm workflow` are done, with 8 and 11 end-to-end tests.
- Agent access is off by default (`agentAccess`). All four tools are read-only and apply the current capture filter to every row. `project_context` does not run Git for an agent.
- A workflow value is quoted for the shell. A step that runs its text again (`ssh host {{x}}`, `declare -i`) can still execute a value.
- D4: schedules use launchd on macOS and systemd timers on Linux. No real job was loaded in a test.

### Phase 8: terminal workspace

Inline app on the phase 5 picker and `theme`, with more rows than the picker. Views in order: projects, sessions, files, Git. Each view ships alone. The design is in `docs/workspace.md`.

#### Phase 8 results

- The workspace is done: `hmmws` at the prompt, or `hmm ws` to print the choice. 33 cases pass in zsh, bash 5.3 and fish. The first frame takes 19 ms with 22,838 rows and 2,000 sessions.
- The four views follow `docs/workspace.md`. The file is `workspace_view.blood`, because `workspace.blood` is a reserved name.

### Phase 9: switch

- 9.1 is done: `scripts/install.sh` and `scripts/uninstall.sh`, tested only with temporary prefixes. Nothing is installed for the user.
- 9.2 is done: a native build in a Debian 13 arm64 container passes all 197 unit tests and every suite with zsh 5.9, bash 5.2 and fish 4.0. The picker has 105 passes and 3 skips, because bash 3.2 exists only on macOS. x86_64, other distributions and a real systemd timer are not tested.
- 9.3 is done. Same history copy (22,838 commands), both tools without a service, dense model only for `hmm`, median of 15 in ms:

  | | record | suggest | suggest with a prefix | search by words | search in English |
  |---|---|---|---|---|---|
  | hmm | 24 | 32 | 17 | 39 | 41 |
  | smcli | 7 | 35 | 12 | 107 | 104 |

  smcli searches by keyword only in this mode. With its service it can be faster and searches by meaning; that was not measured. `record` runs in the background.
- `hmm` creates its database with mode 0600. Before this fix, a custom `HMM_DB` path left it readable by other users.
- 9.4 and 9.5 are open and need the user.
- License lines that could not be confirmed are marked in `THIRD_PARTY_NOTICES.md`. Settle them before publishing.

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
| D2 | How does content search work without `fff`? | Decided: call `rg` when it is installed, else scan with `walk` | Done |
| D3 | Is an approximate vector index needed? | Decided: no, use the `themble` method | Done |
| D4 | Does workflow scheduling use the OS scheduler or an `hmm` process? | OS scheduler | Before 7.5 |
| D5 | Keep the sparse model of the `themble` method? It never raised a benchmark score for shell history and adds 15 to 35 ms. | Decided by the user: keep it | Done |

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
