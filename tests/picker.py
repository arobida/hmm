#!/usr/bin/env python3
"""Drives `hmm pick`, the picker keys and `@@` completion in real zsh, bash and fish sessions.

Every session gets a temporary HOME, ZDOTDIR, HMM_DB and HMM_CONFIG, no startup files and a
synthetic history. A command that runs by mistake prints `ran-42`.

Usage: python3 tests/picker.py --binary ./hmm [--shots DIR] [--only TEXT]   (standard library only)
"""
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
    "zsh": ("zsh", "/bin/zsh", ["-f", "-i"]),
    "bash5": ("bash", "/opt/homebrew/bin/bash", ["--noprofile", "--norc", "-i"]),
    "bash3.2": ("bash", "/bin/bash", ["--noprofile", "--norc", "-i"]),
    "fish": ("fish", "/opt/homebrew/bin/fish", ["--no-config", "-i"]),
}
MODEL = os.environ.get("HMM_TEST_DENSE_MODEL", os.path.expanduser("~/Dev/Apps/smcli/models/blink-shell"))
KEYS = {"upKey": True, "ctrlRKey": True, "ctrlOKey": True, "leftKey": True, "rightKey": True}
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
    def __init__(self, ctx, shell, keys=True, cols=80, rows=24, env=None, before="", after="", history=HISTORY):
        self.kind, program, flags = SHELLS[shell]
        self.work = tempfile.mkdtemp(prefix="hmm-pick-", dir=ctx.tmp)
        self.binary = ctx.binary
        self.db = make_history(ctx.binary, self.work, history)
        cfg = os.path.join(self.work, "config.json")
        with open(cfg, "w") as out:
            config(out, keys)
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
        os.waitpid(self.pid, 0)
        os.close(self.fd)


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


ALL = ["zsh", "bash5", "fish"]
CASES = [
    (insert, ALL), (esc_keeps, ALL), (modes, ALL), (alias_and_multiline, ALL), (text_safety, ALL), (ctrl_c, ALL),
    (narrow, ALL), (resize, ALL), (locked, ALL), (examples, ALL), (examples_from_history, ALL), (plain_tab, ALL + ["bash3.2"]), (keys, ALL),
    (keys_off, ALL + ["bash3.2"]), (no_keys_env, ALL), (kept, ALL), (bash3_tab, ["bash3.2"]),
]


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
