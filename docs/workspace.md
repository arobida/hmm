# Workspace design (phase 8)

`hmm workspace` (short form `hmm ws`) is one inline screen under the prompt with four views. It uses `screen.blood`, `theme.blood` and the list code of the picker. It never uses the alternate screen, and it never runs a command. Like the picker, it prints a result that the shell hook inserts or uses.

## Views

| Key | View | Rows | Enter |
|---|---|---|---|
| `Alt+1` | PROJECTS | Folders with a repository or manifest where commands ran, by recent use. Shows branch, last use and number of commands | Change to the folder |
| `Alt+2` | SESSIONS | Shell sessions, newest first: shell, folder, start, number of commands, failures | Open the commands of the session |
| `Alt+3` | FILES | The files screen of phase 6 for the selected project | Insert the path |
| `Alt+4` | GIT | Branch, operation in progress, changed files with their state | Insert the path |

## Keys

| Key | Action |
|---|---|
| `Tab` / `Shift+Tab` | Next or previous view |
| `Alt+1` to `Alt+4` | Open a view directly; plain digits go to the filter |
| Letters | Filter the rows |
| `↑` `↓` `PgUp` `PgDn` | Move |
| `→` | Open the selected row: a project shows its frequent commands, a session its commands, a Git row its diff summary |
| `←` | Go back one level |
| `Ctrl-Y` | Insert a suggested command for the selected Git row, such as `git add <path>`. It is inserted, not run |
| `Esc` | Clear the filter, then go back, then close |

## Rules

- Rows appear at once from the database. Folder checks and Git status load in the background.
- A selected project sets the scope of the other three views.
- Git runs only through `context.blood`, with its protections, and only for the selected project.
- The list uses 14 rows, or fewer if the terminal is small. At 40 columns only the main column stays.
- Changing the folder uses the same exit code as the picker's folder result, so the shell hook does it.
- No key is bound at the prompt by default.

## Not included

Staging, committing, editing files, a terminal pane and saved layouts. Git changes stay commands that the user runs.
