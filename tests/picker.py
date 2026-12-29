#!/usr/bin/env python3
"""Drives `hmm pick`, the picker keys and `@@` completion in real zsh, bash and fish sessions.

Every session gets a temporary HOME, ZDOTDIR, HMM_DB and HMM_CONFIG, no startup files and a
synthetic history. A command that runs by mistake prints `ran-42`.

Usage: python3 tests/picker.py --binary ./hmm [--shots DIR] [--only TEXT]   (standard library only)
"""
import shells as installed
import argparse, json, os, pty, re, select, shutil, signal, sqlite3, struct, subprocess, sys, tempfile
import fcntl, termios, time, traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screen import Screen  # noqa: E402

class ShellScreen(Screen):
    def csi(self, args, final):
        # fish probes the alternate screen at its start; `open_picker` checks that hmm never uses it.
        if args[:1] in ("?", ">", "<", "="):
            return
        k = max(1, int(args) if args.isdigit() else 1)
        row = self.grid[self.y]
        if final == "@":  # insert characters, which readline uses
            row[self.x:] = ([" "] * k + row[self.x:])[: self.cols - self.x]
        elif final == "P":  # delete characters
            row[self.x:] = (row[self.x + k :] + [" "] * k)[: self.cols - self.x]
        else:
            super().csi(args, final)


SHELLS = {
    "zsh": ("zsh", installed.ZSH, ["-f", "-i"]),
    "bash5": ("bash", installed.BASH5, ["--noprofile", "--norc", "-i"]),
    "bash3.2": ("bash", installed.BASH3, ["--noprofile", "--norc", "-i"]),
    "fish": ("fish", installed.FISH, ["--no-config", "-i"]),
}
MODEL = os.environ.get("HMM_TEST_DENSE_MODEL", os.path.expanduser("~/Dev/Apps/smcli/models/blink-shell"))
KEYS = {"upKey": True, "ctrlRKey": True, "ctrlOKey": True, "leftKey": True, "rightKey": True, "ctrlTKey": True, "ctrlGKey": True}
UP, DOWN, LEFT, RIGHT = "\x1b[A", "\x1b[B", "\x1b[D", "\x1b[C"
ENTER, ESC, TAB, CTRL_C, CTRL_O, CTRL_R, CTRL_U = "\r", "\x1b", "\t", "\x03", "\x0f", "\x12", "\x15"

# Oldest first; the picker shows the last one at the top.
HISTORY = [
    ("git commit -m 'first'", None, 0),
    ("echo héllo-wörld 漢字 $(expr 40 + 2)", None, 0),
    ("printf 'ctl\x1b[2J\x07x %s' ran-$(expr 40 + 2)", None, 0),
    ("echo ran-$(expr 40 + 2)-one\necho ran-$(expr 40 + 2)-two", None, 0),
    ("gst", "git status --short", 0),
    ("make missing-target", None, 2),
    ("echo ran-$(expr 40 + 2)", None, 0),
]


def config(path, keys):
    body = dict(KEYS) if keys else {}
    if os.path.isdir(MODEL):
        body["potionPath"] = MODEL
    path.write(json.dumps(body))


def make_history(binary, work, rows=HISTORY, extra=0):
    """A database with the schema that hmm makes, filled directly."""
    db = os.path.join(work, "history.db")
    env = {"HOME": work, "HMM_DB": db, "HMM_CONFIG": os.path.join(work, "none.json"), "PATH": "/usr/bin:/bin"}
    subprocess.run([binary, "record", "zsh", "s0", "/tmp", "0", "0", "1", "2"], input=b"\ntrue\n", env=env, check=True)
    con = sqlite3.connect(db)
    con.execute("delete from commands")
    session = con.execute("select id from sessions").fetchone()[0]
    now = time.time()
    filler = (
        (f"git log --oneline -n {i} --author=user{i % 37}" if i % 3 == 0 else f"ls -la /srv/project-{i}/src" if i % 3 == 1 else f"docker logs -f service-{i}", None, 0)
        for i in range(extra)
    )
    all_rows = list(filler) + list(rows)
    con.executemany(
        "insert into commands (session, started_at, directory, command, exit_code, expanded_command) values (?,?,?,?,?,?)",
        [(session, now - (len(all_rows) - i) * 30, work, c, code, exp) for i, (c, exp, code) in enumerate(all_rows)],
    )
    con.commit()
    con.close()
    return db


class Term:
    def __init__(self, ctx, shell, keys=True, cols=80, rows=24, env=None, before="", after="", history=HISTORY, tree=None, settings=None):
        self.kind, program, flags = SHELLS[shell]
        self.work = os.path.realpath(tempfile.mkdtemp(prefix="hmm-pick-", dir=ctx.tmp))
        self.binary = ctx.binary
        self.db = make_history(ctx.binary, self.work, history)
        cfg = os.path.join(self.work, "config.json")
        with open(cfg, "w") as out:
            config(out, keys)
        if settings:
            with open(cfg) as src:
                body = {**json.load(src), **settings}
            with open(cfg, "w") as out:
                json.dump(body, out)
        if tree:
            tree(self.work)
        full = {
            "HOME": self.work, "ZDOTDIR": self.work, "HMM_DB": self.db, "HMM_CONFIG": cfg,
            "PATH": "/opt/homebrew/bin:/usr/bin:/bin", "TERM": "xterm-256color", "COLORTERM": "truecolor",
            "LANG": "en_US.UTF-8", "HISTFILE": os.path.join(self.work, "histfile"), "XDG_CONFIG_HOME": os.path.join(self.work, "xdg"),
            "XDG_DATA_HOME": os.path.join(self.work, "xdg"), "XDG_CACHE_HOME": ctx.cache, "BASH_SILENCE_DEPRECATION_WARNING": "1",
            **(env or {}),
        }
        self.screen, self.raw = ShellScreen(cols, rows), b""
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            self.winsize(0, cols, rows)
            os.chdir(self.work)
            os.execve(program, [program] + flags, full)
        self.pump(0.5)
        if self.kind == "fish":
            setup = f"function fish_prompt; echo -n 'PS> '; end; function fish_greeting; end; {before}; {ctx.binary} shell-init fish | source; {after}; clear"
        elif self.kind == "bash":
            setup = f"PS1='PS> '; {before or ':'}; eval \"$({ctx.binary} shell-init bash)\"; {after or ':'}"
        else:
            setup = f"PS1='PS> '; {before or ':'}; eval \"$({ctx.binary} shell-init zsh)\"; {after or ':'}"
        self.send(setup + ENTER, 0.3)
        # The typed line holds "PS>" too, so wait for a prompt that starts a line.
        prompt = lambda: any(l.startswith("PS>") for l in self.screen.lines())
        assert prompt() or self.pump(10, prompt), "no prompt:\n" + self.visible()
        self.pump(0.4)

    def winsize(self, fd, cols, rows):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def pump(self, seconds, until=None):
        end = time.time() + seconds
        while True:
            left = end - time.time()
            if left <= 0:
                return False
            if not select.select([self.fd], [], [], min(left, 0.02))[0]:
                continue
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return False
            if not data:
                return False
            self.raw += data
            self.screen.feed(data)
            self.answer(data)
            if until and until():
                return True

    def answer(self, data):
        """The replies a real terminal gives; bash's Tab macro and fish wait for them."""
        for query in re.findall(rb"\x1b\[(5n|6n|c|0c|>0?q|\?u)", data):
            if query == b"5n":
                os.write(self.fd, b"\x1b[0n")
            elif query == b"6n":
                os.write(self.fd, b"\x1b[%d;%dR" % (self.screen.y + 1, self.screen.x + 1))
            elif query in (b"c", b"0c"):
                os.write(self.fd, b"\x1b[?62;22c")

    def send(self, keys, pause=0.25):
        os.write(self.fd, keys.encode())
        self.pump(pause)

    def type(self, text):
        for c in text:
            os.write(self.fd, c.encode())
            self.pump(0.01)
        self.pump(0.25)

    def text(self):
        return self.screen.text()

    def visible(self):
        return "\n".join(self.screen.lines())

    def wait(self, text, seconds=10, visible=True):
        seen = self.visible if visible else self.text
        if text not in seen() and not self.pump(seconds, lambda: text in seen()):
            raise AssertionError(f"'{text}' did not appear:\n{self.visible()}")

    def gone(self, text, seconds=5):
        if text in self.visible() and not self.pump(seconds, lambda: text not in self.visible()):
            raise AssertionError(f"'{text}' did not go away:\n{self.visible()}")

    def line(self):
        """The command line at the last prompt, with its continuation lines."""
        lines = self.screen.lines()
        at = max(i for i, l in enumerate(lines) if l.startswith("PS>"))
        return "\n".join([lines[at][4:]] + lines[at + 1:]).rstrip()

    def closed(self):
        self.gone("HISTORY 履歴")
        self.gone(" ESC CANCEL")
        self.pump(0.3)

    def not_run(self):
        assert "ran-42" not in self.text(), "a command ran:\n" + self.text()

    def close(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        # The pty goes first: macOS holds a killed shell until its output is read or the pty is gone.
        os.close(self.fd)
        os.waitpid(self.pid, 0)


def open_picker(t, key=CTRL_R, title="HISTORY", foot="ESC CANCEL"):
    mark = len(t.raw)
    t.send(key, 0.1)
    t.wait(f"01 {title}")
    t.wait(foot)
    assert b"\x1b[?1049h" not in t.raw[mark:], "the alternate screen was used"


# ---- cases ----

def insert(ctx, shell):
    t = ctx.term(shell)
    open_picker(t)
    t.type("ran")
    t.send(ENTER, 0.6)
    t.closed()
    assert t.line() == "echo ran-$(expr 40 + 2)", t.visible()
    t.not_run()
    # Enter at the prompt runs it: the text really is in the line buffer.
    t.send(ENTER, 0.6)
    t.wait("ran-42")


def esc_keeps(ctx, shell):
    t = ctx.term(shell)
    t.send("echo one" + ENTER, 0.6)
    t.type("partial words")
    before = t.text().rstrip()
    open_picker(t)
    t.send(ESC, 0.8)
    t.closed()
    assert t.text().rstrip() == before, "Esc changed the screen:\n" + before + "\n---\n" + t.text()


def modes(ctx, shell):
    t = ctx.term(shell)
    open_picker(t)
    for text in ["echo ran-$(expr 40 + 2)", "gst  ↦  git status --short", "x make missing-target"]:
        t.wait(text)
    ctx.shot(t, shell, "history")
    t.send(CTRL_R)
    t.wait("01 SUGGEST")
    t.wait("git commit")
    ctx.shot(t, shell, "suggest")
    t.send(CTRL_R)
    t.wait("01 HISTORY")
    t.send(CTRL_O)
    t.wait("01 EXAMPLES")
    t.wait("CC BY 4.0")
    t.wait("TLDR ")
    t.send(CTRL_O)
    t.wait("01 HISTORY")
    t.type("commit my work")
    t.send(TAB)
    t.wait("01 MEANING")
    t.wait("git commit -m 'first'")
    ctx.shot(t, shell, "meaning")
    t.send(ESC, 0.8)
    t.closed()
    t.not_run()


def alias_and_multiline(ctx, shell):
    t = ctx.term(shell)
    open_picker(t)
    t.type("short")
    t.wait("↦")
    t.send(ENTER, 0.6)
    t.closed()
    assert t.line() == "gst", "the alias name is inserted:\n" + t.visible()
    t.send(CTRL_U + CTRL_C, 0.5)
    open_picker(t)
    t.type("-two")
    t.send(ENTER, 0.8)
    t.closed()
    assert "-one" in t.line() and "-two" in t.line(), t.visible()
    t.not_run()


def text_safety(ctx, shell):
    t = ctx.term(shell)
    open_picker(t)
    t.type("héllo")
    t.send(ENTER, 0.6)
    t.closed()
    assert t.line() == "echo héllo-wörld 漢字 $(expr 40 + 2)", t.visible()
    t.send(CTRL_C, 0.5)
    mark = len(t.raw)
    open_picker(t)
    t.type("ctl")
    t.wait("ran-$(expr 40 + 2)")
    # The stored escape sequence clears the screen; drawn in a row it must not reach the terminal.
    assert b"\x1b[2J" not in t.raw[mark:] and b"\x07" not in t.raw[mark:], "a stored control character reached the terminal"
    t.send(ENTER, 0.8)
    t.closed()
    assert "printf 'ctl" in t.line(), t.visible()
    t.not_run()


def ctrl_c(ctx, shell):
    t = ctx.term(shell)
    t.type("kept words")
    open_picker(t)
    t.send(CTRL_C, 0.8)
    t.closed()
    assert t.line() == "kept words", t.visible()


def narrow(ctx, shell):
    t = ctx.term(shell, cols=40, rows=12)
    # The foot drops the last keys that do not fit.
    open_picker(t, foot="INSERT")
    t.wait("echo ran")
    assert all(len(l) <= 40 for l in t.screen.lines())
    ctx.shot(t, shell, "history-40x12")
    t.type("ran")
    t.send(ENTER, 0.6)
    t.closed()
    assert t.line() == "echo ran-$(expr 40 + 2)", t.visible()


def resize(ctx, shell):
    t = ctx.term(shell)
    open_picker(t)
    for cols, rows in [(40, 10), (100, 30), (80, 24)]:
        t.screen.resize(cols, rows)
        t.winsize(t.fd, cols, rows)
        os.kill(t.pid, signal.SIGWINCH)
        t.pump(1.3)
        t.wait("echo ran")
    t.type("ran")
    t.send(ENTER, 0.8)
    t.closed()
    assert "echo ran-$(expr 40 + 2)" in t.visible(), t.visible()
    t.not_run()


def locked(ctx, shell):
    t = ctx.term(shell)
    t.type("untouched")
    con = sqlite3.connect(t.db, isolation_level=None)
    con.execute("pragma locking_mode=exclusive")
    con.execute("begin exclusive")
    con.execute("delete from commands where 0")
    try:
        t.send(CTRL_R, 0.5)
        t.wait("locked", 30, visible=False)
        t.pump(1.0)
        assert "untouched" in t.visible(), t.visible()
    finally:
        con.close()


def examples(ctx, shell):
    t = ctx.term(shell)
    for typed in ["git @@ undo last commit keep changes", "@@ undo last commit keep changes"]:
        t.type(typed)
        t.send(TAB, 0.2)
        t.wait("01 EXAMPLES", 30)
        t.wait("git reset --soft", 60)
        ctx.shot(t, shell, "examples" if typed.startswith("git") else "examples-all")
        t.send(ESC, 0.8)
        t.closed()
        assert typed in t.line(), t.visible()
        t.send(CTRL_U + CTRL_C, 0.6)
    t.type("sudo tar @@ extract an archive")
    t.send(TAB, 0.2)
    t.wait("01 EXAMPLES", 30)
    t.wait("TLDR ", 60)
    t.pump(1.0)
    t.send(ENTER, 0.8)
    t.closed()
    line = t.line()
    assert line.startswith("sudo tar ") and "@" in line and "@@" not in line, t.visible()
    t.type("Z")
    assert t.line() == line.replace("@", "Z@", 1), f"cursor is not on the first placeholder: {line!r}\n{t.visible()}"


def examples_from_history(ctx, shell):
    """An example chosen after Ctrl-O inside the picker puts the cursor on its first placeholder."""
    t = ctx.term(shell)
    open_picker(t)
    t.send(CTRL_O)
    t.wait("01 EXAMPLES")
    t.type("delete a local git branch")
    t.wait("git branch", 60)
    for _ in range(12):
        if any("▶" in l and "git branch" in l and "@" in l for l in t.screen.lines()):
            break
        t.send(DOWN)
    t.send(ENTER, 0.8)
    t.closed()
    line = t.line()
    assert line.startswith("git branch") and "@" in line, t.visible()
    t.type("Z")
    assert t.line() == line.replace("@", "Z@", 1), t.visible()


def plain_tab(ctx, shell):
    t = ctx.term(shell)
    open(os.path.join(t.work, "uniquefile-qq"), "w").close()
    t.type("cat uniquef")
    t.send(TAB, 1.0)
    t.wait("cat uniquefile-qq")


def bash3_tab(ctx, shell):
    t = ctx.term(shell)
    plain_tab_line = "git @@ undo"
    t.type(plain_tab_line)
    t.send(TAB, 1.0)
    assert t.line().startswith(plain_tab_line) and "EXAMPLES" not in t.visible(), t.visible()
    assert "require Bash 4+" in t.text()
    t.send(CTRL_U + CTRL_C, 0.5)
    t.send(f"clear; {t.binary} pick ran" + ENTER, 0.3)
    t.wait("01 HISTORY")
    t.send(ENTER, 0.8)
    t.wait("echo ran-$(expr 40 + 2)")
    t.not_run()


def keys(ctx, shell):
    """Up, Left and Right open the picker; on a line with text, Left only moves."""
    t = ctx.term(shell)
    for key, title in [(UP, "HISTORY"), (LEFT, "HISTORY"), (RIGHT, "SUGGEST")]:
        open_picker(t, key, title)
        t.send(ESC, 0.8)
        t.closed()
    t.type("ab")
    t.send(LEFT)
    t.type("x")
    assert t.line() == "axb", t.visible()
    t.send(CTRL_U + CTRL_C, 0.5)
    open_picker(t, CTRL_O, "EXAMPLES")
    t.send(ESC, 0.8)
    t.closed()


def keys_off(ctx, shell, env=None, keys_on=False):
    t = ctx.term(shell, keys=keys_on, env=env)
    for key in [CTRL_R, UP]:
        t.send(key, 1.0)
        assert "01 HISTORY" not in t.visible(), t.visible()
        t.send(CTRL_C, 0.5)


def no_keys_env(ctx, shell):
    keys_off(ctx, shell, env={"HMM_NO_KEYS": "1"}, keys_on=True)
    t = ctx.term(shell, env={"HMM_NO_KEYS": "1"})
    t.type("git @@ undo")
    t.send(TAB, 1.0)
    assert "EXAMPLES" not in t.visible()


def kept(ctx, shell):
    """A binding of the user, and one that smcli made, stay."""
    own = {
        "zsh": "mine() { LBUFFER+=MINE }; zle -N mine; _smcli_pick() { LBUFFER+=SMCLI }; zle -N _smcli_pick; bindkey '^R' mine; bindkey '^O' _smcli_pick",
        "bash5": "mine() { READLINE_LINE+=MINE; READLINE_POINT=${#READLINE_LINE}; }; _smcli_pick() { READLINE_LINE+=SMCLI; READLINE_POINT=${#READLINE_LINE}; }; bind -x '\"\\C-r\": mine'; stty discard undef; bind -x '\"\\C-o\": _smcli_pick'",
        "fish": "function mine; commandline -i MINE; end; function _smcli_pick; commandline -i SMCLI; end; stty discard undef; bind \\cr mine; bind \\co _smcli_pick",
    }[shell]
    t = ctx.term(shell, before=own)
    # fish clears the screen after the message.
    assert b"kept existing key bindings" in t.raw or t.pump(5, lambda: b"kept existing key bindings" in t.raw), t.visible()
    t.send(CTRL_R, 0.8)
    t.send(CTRL_O, 0.8)
    assert t.line() == "MINESMCLI", t.visible()
    # Up was free, so it is hmm's.
    t.send(CTRL_U + CTRL_C, 0.5)
    open_picker(t, UP)


# ---- files and content ----

CTRL_A, CTRL_E, CTRL_G, CTRL_T = "\x01", "\x05", "\x07", "\x14"
SHIFT_TAB, ALT_ENTER, CTRL_ENTER = "\x1b[Z", "\x1b\r", "\x1b[13;5u"
ODD = ["my file.txt", "q'uote.txt", "new\nline.txt", "-dash.txt"]


def tree(work):
    """A project with a repository, odd names and a needle in two files."""
    proj = os.path.join(work, "proj")
    for folder in [".git", "src", "docs", "crates/alpha"]:
        os.makedirs(os.path.join(proj, folder), exist_ok=True)
    files = {"src/main.rs": "fn main() {\n    let Needle = 1;\n}\n", "docs/guide.md": "the needle of the guide\n", "crates/alpha/lib.rs": "pub fn a() {}\n"}
    for name in ODD + ["x $(expr 40 + 2).txt"]:
        files[name] = "ok\n"
    for name, body in files.items():
        with open(os.path.join(proj, name), "w") as out:
            out.write(body)


def project(ctx, shell, **options):
    return ctx.term(shell, tree=tree, before="cd proj", **options)


def files_open(t, key=CTRL_T, title="FILES"):
    open_picker(t, key, title)
    t.gone("LOADING")


def pick_file(t, query, key=ENTER):
    t.type(query)
    t.send(key, 0.8)


def files_closed(t):
    t.gone(" ESC CANCEL")
    t.pump(0.3)


def files_insert(ctx, shell):
    t = project(ctx, shell)
    t.type("cat ")
    files_open(t)
    ctx.shot(t, shell, "files")
    pick_file(t, "main")
    files_closed(t)
    assert t.line() == "cat src/main.rs", t.visible()
    t.send(ENTER, 0.6)
    t.wait("Needle = 1")
    # The pick is learned, so it leads a blank query.
    # Another command, so that fish suggests nothing after it.
    t.type("wc ")
    files_open(t)
    rows = [l for l in t.screen.lines() if l.startswith("▶")]
    assert rows and "src/main.rs" in rows[0], t.visible()
    t.send(ESC, 0.8)
    files_closed(t)
    assert t.line() == "wc", t.visible()
    con = sqlite3.connect(t.db)
    assert con.execute("select path, mode, query from file_selections").fetchall() == [("src/main.rs", "files", "main")]
    con.close()


def files_scope(ctx, shell):
    t = project(ctx, shell)
    files_open(t)
    t.wait("~/proj")
    t.type("alpha")
    t.wait("crates/alpha/")
    t.send(CTRL_A, 0.4)
    assert "~/proj" in t.visible() and "→" not in t.visible(), t.visible()
    t.send(TAB, 0.6)
    t.wait("~/proj → ~/proj/crates/alpha")
    t.wait("lib.rs")
    ctx.shot(t, shell, "files-narrowed")
    t.send(SHIFT_TAB, 0.6)
    t.wait("~/proj → ~/proj/crates")
    t.send(SHIFT_TAB, 0.6)
    t.gone("→")
    t.send(SHIFT_TAB, 0.6)
    t.wait("~/proj → ~")
    t.send(SHIFT_TAB, 0.6)
    assert "~/proj → ~ " in t.visible(), t.visible()
    t.send(ESC, 0.8)
    files_closed(t)
    assert t.line() == "", t.visible()


def files_jump(ctx, shell):
    for key in [ALT_ENTER, CTRL_ENTER]:
        t = project(ctx, shell)
        t.type("abc")
        files_open(t)
        pick_file(t, "alpha", key)
        files_closed(t)
        assert t.line() == "abc", t.visible()
        t.send(CTRL_U + CTRL_C, 0.5)
        t.type("basename $PWD")
        t.send(ENTER, 0.6)
        t.wait("alpha")


def files_folders(ctx, shell):
    t = project(ctx, shell)
    t.type("cd ")
    files_open(t)
    t.wait("[FOLDERS]")
    assert "guide.md" not in t.visible(), t.visible()
    pick_file(t, "alpha")
    files_closed(t)
    assert t.line() == "cd crates/alpha/", t.visible()
    t.send(CTRL_U + CTRL_C, 0.5)
    files_open(t)
    t.send(CTRL_T, 0.6)
    t.wait("[FOLDERS]")
    t.send(CTRL_T, 0.6)
    t.wait("[FILES]")
    assert not any(l.rstrip().endswith("crates/alpha/") for l in t.screen.lines() if l.startswith(("▶", "   "))), t.visible()


def files_odd_names(ctx, shell):
    t = project(ctx, shell)
    for i, (query, name) in enumerate([("myfile", "my file.txt"), ("quote", "q'uote.txt"), ("newline", "new\nline.txt"), ("dash", "-dash.txt")]):
        t.type(f"cat ")
        files_open(t)
        pick_file(t, query)
        files_closed(t)
        t.type(f"> out{i} && echo done-$(expr {i} + 0)")
        t.send(ENTER, 0.8)
        t.wait(f"done-{i}")
        with open(os.path.join(t.work, "proj", f"out{i}")) as got:
            assert got.read() == "ok\n", (name, t.visible())
        t.send("\x0c", 0.4)
    t.type("cat ")
    files_open(t)
    pick_file(t, "expr")
    t.wait("cannot insert this name safely", visible=False)
    t.not_run()


def files_refused(ctx, shell):
    t = project(ctx, shell)
    t.type('echo "x ')
    files_open(t)
    pick_file(t, "main")
    t.wait("not inserting a path inside", visible=False)
    t.pump(0.4)
    assert "src/main.rs" not in t.line(), t.visible()
    t.not_run()


def content(ctx, shell, env=None):
    t = project(ctx, shell, env=env)
    t.type("wc ")
    open_picker(t, CTRL_G, "CONTENT")
    t.wait("type to search file contents")
    t.type("needle")
    t.wait("src/main.rs:2")
    t.wait("docs/guide.md:1")
    ctx.shot(t, shell, "content" if not env else "content-no-rg")
    t.type(" of")
    t.gone("src/main.rs:2")
    t.send(ENTER, 0.8)
    files_closed(t)
    assert t.line() == "wc docs/guide.md", t.visible()
    t.not_run()


def content_no_rg(ctx, shell):
    content(ctx, shell, env={"PATH": "/usr/bin:/bin"})


def content_one_file(ctx, shell):
    t = project(ctx, shell)
    files_open(t)
    t.type("main")
    t.wait("▶  src/main.rs")
    t.send(TAB, 0.6)
    t.wait("01 CONTENT")
    t.wait("~/proj/src/main.rs")
    t.type("needle")
    t.wait("src/main.rs:2")
    assert "guide.md" not in t.visible(), t.visible()
    ctx.shot(t, shell, "content-one-file")
    t.send(SHIFT_TAB, 0.6)
    t.wait("01 FILES")
    t.wait("> main")
    # Ctrl-G searches everything; Ctrl-R goes back to the history with its own query.
    t.send(CTRL_G, 0.6)
    t.wait("01 CONTENT")
    t.wait("docs/guide.md:1")
    t.send(CTRL_R, 0.6)
    t.wait("01 HISTORY")


def switch_from_history(ctx, shell):
    t = project(ctx, shell)
    open_picker(t)
    t.type("gst")
    t.send(CTRL_T, 0.6)
    t.wait("01 FILES")
    t.send(CTRL_R, 0.6)
    t.wait("01 HISTORY")
    t.wait("> gst")
    t.send(ESC, 0.8)
    files_closed(t)
    off = project(ctx, shell, settings={"ctrlTKey": False, "ctrlGKey": False})
    open_picker(off)
    off.send(CTRL_T + CTRL_G, 0.8)
    assert "01 HISTORY" in off.visible() and "^T" not in off.visible(), off.visible()
    off.send(ESC, 0.8)
    off.send(CTRL_G, 0.6)
    assert "01 CONTENT" not in off.visible(), off.visible()


def edit_paths(ctx, shell):
    t = project(ctx, shell, history=HISTORY + [("cat src/main.rs", None, 0)], settings=None)
    con = sqlite3.connect(t.db)
    con.execute("update commands set directory = ?", (os.path.join(t.work, "proj"),))
    con.commit()
    con.close()
    open_picker(t)
    t.type("cat src")
    t.send(CTRL_E, 0.8)
    t.wait("01 FILES")
    t.wait("editing: cat @")
    ctx.shot(t, shell, "files-edit-paths")
    pick_file(t, "guide")
    files_closed(t)
    assert t.line() == "cat docs/guide.md", t.visible()
    t.not_run()


def at_completion(ctx, shell):
    t = project(ctx, shell)
    t.type("vim @mainrs")
    t.send(TAB, 1.0)
    assert t.line() == "vim src/main.rs", t.visible()
    t.send(CTRL_U + CTRL_C, 0.5)
    t.type("cd @alph")
    t.send(TAB, 1.0)
    assert t.line() == "cd crates/alpha/", t.visible()
    t.send(CTRL_U + CTRL_C, 0.5)
    t.type("cat @.rs")
    t.send(TAB, 1.0)
    t.wait("01 FILES")
    t.wait("> .rs")
    t.gone("LOADING")
    t.send(CTRL_U)
    t.type("lib")
    t.send(ENTER, 0.8)
    files_closed(t)
    assert t.line() == "cat crates/alpha/lib.rs", t.visible()
    t.send(CTRL_U + CTRL_C, 0.5)
    for typed in ["npm i @types/node", 'echo "@mainrs']:
        t.type(typed)
        t.send(TAB, 1.0)
        assert t.line() == typed, t.visible()
        t.send(CTRL_U + CTRL_C, 0.5)
    # Plain completion still works.
    t.type("cat docs/gu")
    t.send(TAB, 1.0)
    assert t.line() == "cat docs/guide.md", t.visible()


def files_narrow(ctx, shell):
    t = project(ctx, shell, cols=40, rows=12)
    open_picker(t, CTRL_T, "FILES", foot="INSERT")
    t.gone("LOADING")
    assert all(len(l) <= 40 for l in t.screen.lines()), t.visible()
    ctx.shot(t, shell, "files-40")
    t.send(ESC, 0.8)
    files_closed(t)
    open_picker(t, CTRL_G, "CONTENT", foot="INSERT")
    t.type("needle")
    t.wait(":2")
    ctx.shot(t, shell, "content-40")


def file_colors(ctx, shell):
    colors = {"LS_COLORS": "di=01;35:*.md=33"}
    seen = {}
    for name, env, on in [("on", colors, True), ("off", colors, False), ("plain", {**colors, "NO_COLOR": "1"}, True)]:
        t = project(ctx, shell, env=env, settings={"atCompletionLsColors": on})
        mark = len(t.raw)
        files_open(t)
        t.wait("guide.md")
        t.pump(0.5)
        seen[name] = bytes(t.raw[mark:])
    sgr = lambda data: set(p for m in re.findall(rb"\x1b\[([0-9;:]*)m", data) for p in [m])
    magenta = lambda data: any(re.search(rb"(^|;)(35|38;5;5)($|;)", m) for m in sgr(data))
    assert magenta(seen["on"]) and not magenta(seen["off"]) and not magenta(seen["plain"]), sgr(seen["on"])


def command_colors(ctx, shell):
    for env, colored in [({}, True), ({"NO_COLOR": "1"}, False)]:
        t = ctx.term(shell, env=env, history=[("grep -rn 'a b' src/x | wc", None, 0), ("true", None, 0)])
        mark = len(t.raw)
        open_picker(t)
        t.wait("grep -rn")
        t.pump(0.5)
        codes = re.findall(rb"\x1b\[([0-9;:]*)m", bytes(t.raw[mark:]))
        # The string is green, in the terminal's own palette.
        green = any(re.search(rb"(^|;)(32|38;5;2)($|;)", c) for c in codes)
        assert green == colored, codes
        ctx.shot(t, shell, "history-colors" if colored else "history-no-color")


def menu(ctx, shell):
    t = ctx.term(shell)
    t.type(f"{t.binary}")
    t.send(ENTER, 0.2)
    t.wait("01 MENU")
    t.wait("Check health")
    ctx.shot(t, shell, "menu")
    t.send(ESC, 0.8)
    t.gone("01 MENU")
    t.send("\x0c", 0.4)
    t.type(f"{t.binary}")
    t.send(ENTER, 0.2)
    t.wait("01 MENU")
    t.send(DOWN * 9 + ENTER, 0.8)
    t.wait("usage: hmm COMMAND")
    t.send("\x0c", 0.4)
    t.type(f"{t.binary}")
    t.send(ENTER, 0.2)
    t.wait("01 MENU")
    t.send(ENTER, 0.4)
    t.wait("type the search for")
    t.type("make missing")
    t.send(ENTER, 1.5)
    t.wait("make missing-target", visible=False)
    t.send("\x0c", 0.4)
    t.type(f'echo "[$({t.binary} 2>&1)]"')
    t.send(ENTER, 0.8)
    t.wait("no command")


def big_tree(work):
    for d in range(500):
        folder = os.path.join(work, "proj", f"dir{d:03}")
        os.makedirs(folder, exist_ok=True)
        for f in range(100):
            open(os.path.join(folder, f"file{f:03}.txt"), "w").close()
    open(os.path.join(work, "proj", "dir499", "zz-last-one.rs"), "w").close()


def files_big(ctx, shell):
    t = ctx.term(shell, tree=big_tree, before="cd proj")
    start = time.perf_counter()
    os.write(t.fd, CTRL_T.encode())
    assert t.pump(10, lambda: "dir000/" in t.visible()), t.visible()
    first = (time.perf_counter() - start) * 1000
    listing = "LOADING" in t.visible()
    start = time.perf_counter()
    os.write(t.fd, b"zzlast")
    assert t.pump(10, lambda: "> zzlast" in t.visible()), t.visible()
    typed = (time.perf_counter() - start) * 1000
    t.wait("dir499/zz-last-one.rs", 30)
    t.gone("LOADING", 30)
    t.wait("50501")
    print(f"     {shell}: first rows {first:.0f} ms (still listing: {listing}), six keys shown in {typed:.0f} ms")
    ctx.shot(t, shell, "files-50000")
    assert typed < 500, typed


def content_no_orphan(ctx, shell):
    """A slow `rg` is stopped with its search: none is left after the query changes and the picker closes."""
    def slow(work):
        tree(work)
        os.makedirs(os.path.join(work, "bin"))
        script = os.path.join(work, "bin", "rg")
        with open(script, "w") as out:
            out.write(f"#!/bin/sh\necho $$ >> {work}/pids\nsleep 0.4\nexec {installed.RG} \"$@\"\n")
        os.chmod(script, 0o755)
    work = {}
    def make(path):
        work["path"] = path
        slow(path)
    t = ctx.term(shell, tree=make, before="cd proj", settings=None)
    t.send("\x0c", 0.3)
    prefix = f"export PATH={work['path']}/bin:$PATH" if t.kind != "fish" else f"set -gx PATH {work['path']}/bin $PATH"
    t.type(prefix)
    t.send(ENTER, 0.5)
    open_picker(t, CTRL_G, "CONTENT")
    t.type("nee")
    t.send("d", 0.15)
    t.send(ESC, 1.5)
    files_closed(t)
    pids = [int(p) for p in open(os.path.join(work["path"], "pids")).read().split()]
    assert pids, "rg did not run"
    for pid in pids:
        try:
            os.kill(pid, 0)
            raise AssertionError(f"rg {pid} is still running")
        except ProcessLookupError:
            pass


def example_words(ctx, shell):
    """A plain question lists examples with descriptions, and neither editor keys nor unrelated history."""
    history = [("ls -la /srv/unrelated-thing", None, 0), ("docker logs -f service-unrelated", None, 0)]
    for cols, name in [(80, "examples-undo"), (40, "examples-undo-40")]:
        t = ctx.term(shell, history=history, cols=cols)
        open_picker(t, CTRL_O, "EXAMPLES", foot="INSERT")
        t.type("undo last commit keep changes")
        t.wait("git reset", 30)
        t.gone("LOADING", 30)
        t.pump(1.0)
        screen = t.visible()
        assert "<Esc>" not in screen and "unrelated" not in screen, screen
        rows = [l for l in screen.splitlines() if "git reset" in l]
        assert "undo" in screen.lower().replace("> undo", ""), screen
        if cols == 80:
            assert any(re.search(r"(TLDR|CHEAT) +.*  [A-Z].*[a-z]", l) for l in screen.splitlines()), screen
        ctx.shot(t, shell, name)


ALL = ["zsh", "bash5", "fish"]
FILE_CASES = [(c, ALL) for c in (files_insert, files_scope, files_jump, files_folders, files_odd_names, files_refused, content, content_no_rg,
    content_one_file, switch_from_history, edit_paths, at_completion, files_narrow, file_colors, command_colors, menu, files_big, content_no_orphan, example_words)]
CASES = [
    (insert, ALL), (esc_keeps, ALL), (modes, ALL), (alias_and_multiline, ALL), (text_safety, ALL), (ctrl_c, ALL),
    (narrow, ALL), (resize, ALL), (locked, ALL), (examples, ALL), (examples_from_history, ALL), (plain_tab, ALL + ["bash3.2"]), (keys, ALL),
    (keys_off, ALL + ["bash3.2"]), (no_keys_env, ALL), (kept, ALL), (bash3_tab, ["bash3.2"]),
] + FILE_CASES


class Context:
    def __init__(self, binary, shots):
        self.binary, self.shots, self.open = binary, shots, []
        self.tmp = tempfile.mkdtemp(prefix="hmm-picker-test-")
        self.cache = os.path.join(self.tmp, "cache")

    def term(self, shell, **options):
        t = Term(self, shell, **options)
        self.open.append(t)
        return t

    def shot(self, t, shell, name):
        if self.shots and shell == "zsh":
            os.makedirs(self.shots, exist_ok=True)
            t.pump(0.4)
            with open(os.path.join(self.shots, f"{name}.txt"), "w") as out:
                out.write("\n".join(t.screen.lines()) + "\n")


def first_frame(ctx):
    """Time from the start of `hmm pick` to its title on the pty, on 22,838 rows."""
    work = tempfile.mkdtemp(prefix="hmm-time-", dir=ctx.tmp)
    db = make_history(ctx.binary, work, extra=22838 - len(HISTORY))
    cfg = os.path.join(work, "config.json")
    with open(cfg, "w") as out:
        config(out, False)
    env = {"HOME": work, "HMM_DB": db, "HMM_CONFIG": cfg, "XDG_CACHE_HOME": ctx.cache, "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "COLORTERM": "truecolor"}

    def run(keys, marker):
        start = time.perf_counter()
        pid, fd = pty.fork()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            os.execve(ctx.binary, [ctx.binary, "pick"], env)
        screen, first, seen = Screen(80, 24), None, b""
        def read_until(text, seconds=30):
            end = time.time() + seconds
            while time.time() < end:
                if select.select([fd], [], [], 0.001)[0]:
                    screen.feed(os.read(fd, 65536))
                    if text in "\n".join(screen.lines()):
                        return True
            return False
        assert read_until("01 HISTORY")
        first = (time.perf_counter() - start) * 1000
        time.sleep(0.5)
        while select.select([fd], [], [], 0.05)[0]:
            screen.feed(os.read(fd, 65536))
        took = None
        if keys:
            os.write(fd, keys.encode())
            read_until(f"> {keys}")
            start = time.perf_counter()
            os.write(fd, b"\t")
            assert read_until(marker)
            took = (time.perf_counter() - start) * 1000
        head = screen.lines()
        os.write(fd, b"\x1b")
        end = time.time() + 30
        while time.time() < end:
            try:
                if select.select([fd], [], [], 0.05)[0] and not os.read(fd, 65536):
                    break
            except OSError:
                break
        os.waitpid(pid, 0)
        os.close(fd)
        return first, took, head

    samples = sorted(run("", "")[0] for _ in range(11))
    _, cold, _ = run("list the files", "01 MEANING")
    _, warm, head = run("list the files", "01 MEANING")
    print(f"first frame, 22,838 rows: median {samples[5]:.1f} ms, worst {samples[-1]:.1f} ms")
    print(f"Tab (meaning search): first {cold:.0f} ms, with a vector cache {warm:.0f} ms")
    assert samples[5] < 100, "the first frame is slow"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--shots")
    parser.add_argument("--only", help="run the cases whose name or shell contains this")
    parser.add_argument("--shard", help="I/N: run every Nth case from I, without the timing; run the shards in parallel")
    args = parser.parse_args()
    shard, shards = map(int, (args.shard or "0/1").split("/"))
    number = -1
    ctx = Context(os.path.abspath(args.binary), args.shots and os.path.abspath(args.shots))
    failed, passed = [], 0
    for case, shells in CASES:
        for shell in shells:
            name = f"{case.__name__} {shell}"
            number += 1
            if (args.only and args.only not in name) or number % shards != shard:
                continue
            if not os.path.exists(SHELLS[shell][1]):
                print("SKIP", name)
                continue
            try:
                case(ctx, shell)
                passed += 1
                print("ok  ", name, flush=True)
            except Exception:
                failed.append(name)
                print("FAIL", name)
                print(traceback.format_exc()[-1800:], flush=True)
            finally:
                for t in ctx.open:
                    t.close()
                ctx.open.clear()
    if (not args.only and not args.shard) or args.only == "time":
        first_frame(ctx)
    shutil.rmtree(ctx.tmp, ignore_errors=True)
    print(f"{passed} passed, {len(failed)} failed: {', '.join(failed)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
