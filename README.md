# hmm

`hmm` is a shell history tool for zsh, bash and fish. It records each command with its folder and exit status.
It searches the history by words and by meaning, suggests the next command and shows command examples.
It puts a command at the prompt. It does not run it, except a workflow that you start or schedule.
It is written in [Blood](https://github.com/anomalyco/blood) and runs on macOS and Linux. It is tested on macOS and on Debian 13 (arm64).

## Install

You need `blood` 0.0.26 with the packages of `package.lock` already fetched (`blood build` in this folder fetches them).

```sh
scripts/install.sh                    # to ~/.local
scripts/install.sh --prefix DIR
```

The script builds `hmm`, installs `DIR/bin/hmm` and `DIR/share/hmm`, and runs `hmm health`.
It uses no network and no `sudo`, and it changes no shell file. Run it again to update.

## First steps

1. Import your history: `hmm import smcli` or `hmm import atuin`.
2. Add one line to the end of your shell's startup file. Use the full path if `hmm` is not on your `PATH`.

   ```sh
   eval "$(hmm shell-init zsh)"      # ~/.zshrc
   eval "$(hmm shell-init bash)"     # ~/.bashrc
   hmm shell-init fish | source      # ~/.config/fish/config.fish
   ```

3. Optional: choose picker keys with `hmm init`, or turn them all on:
   `hmm init --keys up,ctrl-r,left,right,ctrl-t,ctrl-g,ctrl-o`
4. Optional: `hmm reindex --download` downloads the `minishlab/shimmer` model from huggingface.co.
   Search then also matches with that model. It did not improve the results in our benchmark, and it adds 15 to 35 ms.
   No other command uses the network by itself.

## Commands

| Command | What it does |
|---|---|
| `hmm search QUERY` | Searches the history by words and meaning |
| `hmm history` | Lists commands, newest first |
| `hmm suggest` | Lists commands to run next in this folder |
| `hmm pick` | Opens the picker and prints your choice |
| `hmm` | Opens a menu of the commands |
| `hmmws` | Opens the workspace: projects, sessions, files and Git. The shell line defines it, so that it can change the folder |
| `hmm context` | Shows the repository and projects of a folder |
| `hmm workflow save/list/run/schedule` | Saves and runs chains of commands |
| `hmm import smcli/atuin/jsonl` | Adds another history |
| `hmm prune --dry-run` | Lists stored commands that the filter now refuses |
| `hmm init` | Chooses keys and the model |
| `hmm health` | Checks paths, config, database, models and cache |
| `hmm reindex`, `hmm indexes` | Rebuilds, lists or removes search caches |
| `hmm mcp` | Serves an AI agent, read-only |
| `hmm shell-init SHELL`, `hmm record` | Used by the shell hooks |

`hmm COMMAND --help` shows the options.

## Keys

All keys are off until `hmm init` turns them on. A key that another tool bound stays with that tool.

| Key | Picker |
|---|---|
| Ctrl-R, Up | History |
| Left on an empty line | History |
| Right on an empty line | Suggestions |
| Ctrl-O | Command examples |
| Ctrl-T | Files |
| Ctrl-G | File contents |

The hook also handles Tab: `@@ question` shows command examples, and `@word` completes a file.
bash 3.2 has no picker keys and no `@@`.

## Files

| Path | Content |
|---|---|
| `~/.config/hmm/config.json` | Settings |
| `~/.local/state/hmm/history.db` | History |
| `~/.cache/hmm` | Search caches |

The `XDG_CONFIG_HOME`, `XDG_STATE_HOME` and `XDG_CACHE_HOME` variables move these folders.
`HMM_CONFIG` and `HMM_DB` name another config file or database.

## Privacy

The history stays on your computer. It is not encrypted.

- A command that starts with a space is not recorded.
- `secretsFilter` (on) refuses commands that hold a known token shape, such as an AWS or GitHub token.
  It does **not** recognize a plain password.
- `historyFilter` and `cwdFilter` in the config are lists of regular expressions for commands and folders to refuse.
- After you change a filter, run `hmm prune --dry-run`, then `hmm prune`. `prune` deletes rows permanently.
- Agent access is off. `"agentAccess": true` in the config lets `hmm mcp` answer an AI agent.
  It is read-only and applies the current filter to each row. A plain password in an old command can still reach the agent,
  and the agent can send what it reads to its provider.

## Next to smcli

`hmm` has its own database and config, so both tools can record at the same time. `hmm import smcli` adds the
smcli history, and you can run it again. Put the `hmm` line after the smcli line: `hmm` then handles `@@` and `@word`.
On bash 3.2 the two tools cannot both record.

## Uninstall

```sh
~/.local/share/hmm/uninstall.sh              # keeps history and config
~/.local/share/hmm/uninstall.sh --purge      # also deletes them, after a question
```

For another prefix, add `--prefix DIR`. Before you uninstall, remove schedules: `hmm workflow list`, then
`hmm workflow unschedule NAME`. After it, delete the `hmm shell-init` line from your startup file.
`--purge` does not delete a database or config that `HMM_DB` or `HMM_CONFIG` names, or the shared `~/.cache/m2v-bd` models.

## Tests

```sh
blood check && blood test
blood build -o hmm && python3 tests/cli.py --binary ./hmm
python3 tests/install.py
```

Licenses of the shipped parts are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Benchmark

`bench/` times `smcli` and `hmm` from outside, with a synthetic history in temporary folders. It ports
smcli's `scripts/bench-baseline.py`. Build both release binaries first, and leave the computer idle.

```sh
blood build -o hmm --release
(cd bench && blood build -o bench --release)
bench/bench --smcli ~/Dev/Apps/smcli/target/release/smcli --hmm ./hmm
```

- `--rows 1000 10000` and `--samples 20` set the size. The default sizes are 1000, 10000 and 100000 rows.
- `--service on` measures smcli through its service, and adds its file and Git searches (`--repo-files 10000`).
- Each run adds a line to `bench/baselines.jsonl` and rewrites `bench/changes.md`.
- "First" is the first run for a fixture, not a cold disk. "Warm" still starts a new process.
- A hook time is the time from a command to the next prompt. The overhead subtracts the same shell without hooks.
- The model is not installed in the temporary folders, so both programs search by keywords.
